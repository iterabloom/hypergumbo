# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/scala.py
"""What the Scala analyzer binds itself, and what it hands the shared pass (ADR-0064).

The analyzer binds a call only on Scala's own scoping, read by position: a
``def`` that a block or a type around the call declares
(``own_type`` for the type the call is written in, ``lexical_scope`` for any
other scope), ``this.m()`` on the type's own member, a member an import of a
same-file object brings in (``import``). A bare ``Foo(x)`` that names a type
keeps its earlier route (the shared pass looks a bare Scala call up among
functions only). Every other call is emitted unresolved with the facts the
shared linkers read, and they decide from the caller's file's import table
(``AnalysisResult.import_scopes``):

* ``receiver_type_hint``: the receiver's type as the file establishes it;
* ``qualifier``: an untyped receiver that names an owner (``Util.helper()``);
* ``enclosing_class`` (with ``enclosing_class_id``, found by position) for a
  bare call and ``this.m()``, with ``super_receiver`` for ``super.m()``;
* ``argument_count`` on every stub; ``new Foo(x)`` is an ``instantiates``
  stub of the type as written.

Every symbol carries its full declared name in ``qualified_name``, and no id
moves for it. The first half pins the analyzer, route by route; the second
runs the whole pipeline, each case with a namesake elsewhere that a bind by
name would reach or tie with.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.scala import (
    _TypeContext,
    _qualified_in_context,
    analyze_scala,
)


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _analyze(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    return analyze_scala(_write(tmp_path, files))


def _calls(result: AnalysisResult, caller: str, edge_type: str = "calls") -> list[Edge]:
    """The edges of ``edge_type`` the analyzer emits from the symbol named ``caller``."""
    src = next(s.id for s in result.symbols if s.name == caller)
    return [e for e in result.edges if e.edge_type == edge_type and e.src == src]


def _one(edges: list[Edge], callee: str) -> Edge:
    found = [e for e in edges if (e.meta or {}).get("callee_name") == callee
             or e.dst.split(":")[-2] == callee or e.dst.split(":")[-2].endswith("." + callee)]
    assert len(found) == 1, (callee, [(e.dst, e.meta) for e in edges])
    return found[0]


_FACTS = ("receiver_type_hint", "qualifier", "enclosing_class", "super_receiver",
          "call_construct", "stdlib_member_name", "argument_count")


def _facts(edge: Edge) -> dict[str, Any]:
    assert not edge.is_resolved, edge.dst
    meta = edge.meta or {}
    return {k: meta[k] for k in _FACTS if k in meta}


def _bound(edge: Edge) -> tuple[str, str]:
    """(target's name, mark) of a call the analyzer bound itself."""
    assert edge.is_resolved, (edge.dst, edge.meta)
    return edge.dst.split(":")[-2], (edge.meta or {})["resolved_by"]


def _line(edges: list[Edge], line: int) -> Edge:
    found = [e for e in edges if e.line == line]
    assert len(found) == 1, (line, [(e.line, e.dst) for e in edges])
    return found[0]


# --------------------------------------------------------------- the table

def _scope(result: AnalysisResult, path: str) -> Any:
    return result.import_scopes[path]


def test_own_namespace_by_the_form_of_the_package_clauses(tmp_path: Path) -> None:
    """``package a.b`` opens ``a.b`` only; chained or several clauses open
    several packages (no ``own_namespace``); no clause is the unnamed package;
    one braced package holding everything is that package."""
    result = _analyze(tmp_path, {
        "Single.scala": "package a.b\n\nclass S\n",
        "Chained.scala": "package a\npackage b\n\nclass C\n",
        "None.scala": "class N\n",
        "Braced.scala": "package p.q {\n  class B\n}\n",
        "Mixed.scala": "package p {\n  class M\n}\nclass Out\n",
        "Nested.scala": "package p {\n  package q { class Z }\n}\n",
    })
    assert _scope(result, "Single.scala").own_namespace == "a.b"
    assert _scope(result, "Chained.scala").own_namespace is None
    assert _scope(result, "None.scala").own_namespace == ""
    assert _scope(result, "Braced.scala").own_namespace == "p.q"
    assert _scope(result, "Mixed.scala").own_namespace is None
    assert _scope(result, "Nested.scala").own_namespace is None
    assert not _scope(result, "Single.scala").library_names_screened


def test_every_import_form_is_recorded(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "lib/Lib.scala": "package lib\n\nobject Obj { def f(): Int = 1 }\nclass C\nclass D\n",
        "app/Main.scala": (
            "package app\n\n"
            "import lib.C\n"
            "import lib.{D => E, Hidden => _, given}\n"
            "import lib.Obj._\n"
            "import scala.collection.*\n"
            "import java.util.{_}\n"
            "import scala.concurrent.{Future as Fut}\n"
            "import scala.util.Try as T\n"
            "import scala\n"
            "class Main\n"
        ),
    })
    scope = _scope(result, "app/Main.scala")
    assert (scope.named("C").module, scope.named("C").name) == ("lib", "C")
    assert (scope.named("E").module, scope.named("E").name) == ("lib", "D")
    assert scope.named("Hidden") is None
    assert (scope.named("Fut").module, scope.named("Fut").name) == ("scala.concurrent", "Future")
    assert (scope.named("T").module, scope.named("T").name) == ("scala.util", "Try")
    assert scope.wildcard_modules == ("lib.Obj", "scala.collection", "java.util")


def test_a_relative_import_is_placed_where_scala_finds_its_first_name(tmp_path: Path) -> None:
    """Relative to a package a chained clause opens, through an earlier
    import, through a wildcard import, rooted at ``_root_``; an import of a
    value's members is left out."""
    result = _analyze(tmp_path, {
        "cats/syntax/All.scala": "package cats.syntax\n\nobject all { def f(): Int = 1 }\n",
        "cats/data/Nel.scala": "package cats\npackage data\n\nclass Nel\n",
        "cats/data/Use.scala": (
            "package cats\npackage data\n\n"
            "import syntax.all._\n"
            "import scala.collection.{mutable => cm}\n"
            "import cm.AnyRefMap\n"
            "import _root_.cats.data.Nel\n"
            "import cats._\n"
            "import data.{Nel => N}\n"
            "class Use {\n  def go(ctx: Ctx): Unit = {\n    import ctx._\n  }\n}\n"
        ),
    })
    scope = _scope(result, "cats/data/Use.scala")
    assert "cats.syntax.all" in scope.wildcard_modules
    assert scope.named("AnyRefMap").module == "scala.collection.mutable"
    assert scope.named("Nel").module == "cats.data"
    assert scope.named("N").module == "cats.data"
    assert "ctx" not in scope.wildcard_modules
    assert all("ctx" not in m for m in scope.wildcard_modules)


def test_a_relative_import_through_an_earlier_wildcard(tmp_path: Path) -> None:
    """``import cats._`` brings the package ``cats.syntax`` into scope, so a
    later ``import syntax.all._`` in another package names ``cats.syntax.all``."""
    result = _analyze(tmp_path, {
        "cats/syntax/All.scala": "package cats.syntax\n\nobject all { def f(): Int = 1 }\n",
        "x/Use.scala": "package x\n\nimport cats._\nimport syntax.all._\n\nclass Use\n",
    })
    assert _scope(result, "x/Use.scala").wildcard_modules == ("cats", "cats.syntax.all")


def test_one_name_two_imports_is_left_out(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"Main.scala": (
        "package app\n\n"
        "object A {\n  import x.Thing\n}\n"
        "object B {\n  import y.Thing\n}\n"
    )})
    assert _scope(result, "Main.scala").named("Thing") is None


# ------------------------------------------------------------ declared names

def test_every_kind_carries_its_full_declared_name(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"Obj.scala": (
        "package a.b\n\n"
        "object Obj {\n"
        "  class Deferred(x: Int) {\n"
        "    def this() = this(0)\n"
        "    def go(x: Int): Int = { def local(): Int = x; local() }\n"
        "    val cache: Int = 0\n"
        "  }\n"
        "  def make(): Deferred = new Deferred(1)\n"
        "  given ord: Ordering[Int] = Ordering.Int\n"
        "}\n"
        "enum Color { case Red }\n"
        "def top(): Int = 1\n"
        "val v: Int = 1\n"
    )})
    names = {(s.kind, s.name): s.qualified_name for s in result.symbols if s.kind != "file"}
    assert names == {
        ("object", "Obj"): "a.b.Obj",
        ("class", "Deferred"): "a.b.Obj.Deferred",
        ("constructor", "Deferred.this"): "a.b.Obj.Deferred.this",
        ("method", "Deferred.go"): "a.b.Obj.Deferred.go",
        ("method", "Deferred.local"): "a.b.Obj.Deferred.go.local",
        ("field", "Deferred.cache"): "a.b.Obj.Deferred.cache",
        ("method", "Obj.make"): "a.b.Obj.make",
        ("instance", "ord"): "a.b.Obj.ord",
        ("enum", "Color"): "a.b.Color",
        ("field", "Color.Red"): "a.b.Color.Red",
        ("function", "top"): "a.b.top",
        ("variable", "v"): "a.b.v",
    }


def test_a_braced_package_is_named_once_and_a_package_object_member_is_its_package(
    tmp_path: Path,
) -> None:
    """A file whose only definition is ``package a { class C }`` named its
    class ``a.a.C``: the braced clause was read as the file's package AND as
    a scope. A member of ``package object util`` is a member of ``a.util``."""
    result = _analyze(tmp_path, {
        "Br.scala": "package a { class C }\n",
        "Hb.scala": "package x\npackage y { class D }\n",
        "Po.scala": "package a\n\npackage object util {\n  def f(): Int = 1\n  class In\n}\n",
    })
    names = {s.name: s.qualified_name for s in result.symbols if s.kind != "file"}
    assert names == {"C": "a.C", "D": "x.y.D", "f": "a.util.f", "In": "a.util.In"}


def test_the_package_is_hashed_by_no_stable_id(tmp_path: Path) -> None:
    """The ruling this batch stands on: writing the declared name moves no id.
    One file at one path in two packages: every stable id is the same."""
    body = (
        "object Obj {\n  def f(x: Int): Int = x\n  val v: Int = 1\n  class In\n}\n"
        "class C { def this(s: String) = this() }\ntrait T\nenum E { case A }\n"
        "def top(): Int = 1\nval w: Int = 1\n"
    )
    first = _analyze(tmp_path / "one", {"F.scala": "package aa\n\n" + body})
    second = _analyze(tmp_path / "two", {"F.scala": "package bb.cc\n\n" + body})
    ids = lambda r: sorted((s.kind, s.name, s.stable_id) for s in r.symbols)  # noqa: E731
    assert ids(first) == ids(second)
    assert {s.qualified_name for s in first.symbols} != {s.qualified_name for s in second.symbols}


def test_a_def_declares_the_parameters_of_its_first_clause(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"P.scala": (
        "object P {\n"
        "  def a(x: Int = 1, xs: String*)(implicit e: E): Int = 1\n"
        "  def b(using x: X): Int = 2\n"
        "  def c: Int => Int = identity\n"
        "  def d(): Int = 3\n"
        "  def e(f: Int)(g: Int): Int = 4\n"
        "}\n"
    )})
    params = {s.name: (s.meta or {}).get("parameters") for s in result.symbols if s.kind == "method"}
    assert params["P.a"] == [
        {"name": "x", "type": "Int", "default": True},
        {"name": "xs", "type": "String*", "default": False, "variadic": True},
    ]
    assert params["P.b"] is None
    assert params["P.c"] is None
    assert params["P.d"] == []
    assert params["P.e"] == [{"name": "f", "type": "Int", "default": False}]


# ----------------------------------------------- what the analyzer binds

_SCOPES = """package app

def top(): Int = 1

object Outer {
  def outer(): Int = 1
  class Svc {
    def run(): Int = 1
    def pick(a: Int): Int = a
    def pick(a: Int, b: Int): Int = a + b
    val handler: Int => Int = identity
    def go(f: Int => Int): Unit = {
      def local(): Int = 2
      run()
      pick(1, 2)
      local()
      outer()
      top()
      f(1)
      this.run()
      handler(1)
      this.handler(2)
    }
  }
}
"""


def test_a_bare_call_binds_the_declaration_scala_scoping_gives_it(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"Scopes.scala": _SCOPES})
    edges = _calls(result, "Svc.go")
    assert _bound(_line(edges, 14)) == ("Svc.run", "own_type")
    assert _line(edges, 15).dst.split(":")[1] == "Scopes.scala"
    assert _line(edges, 15).dst.split(":")[2] == "10-10"  # the two-parameter overload
    assert _bound(_line(edges, 16)) == ("Svc.local", "lexical_scope")
    assert _bound(_line(edges, 17)) == ("Outer.outer", "lexical_scope")
    assert _bound(_line(edges, 18)) == ("top", "lexical_scope")
    assert _bound(_line(edges, 20)) == ("Svc.run", "own_type")
    # A member ``val`` is never a call's target (WI-jusus): reported.
    assert _facts(_line(edges, 21)) == {"enclosing_class": "Svc", "argument_count": 1}
    assert _facts(_line(edges, 22)) == {
        "enclosing_class": "Svc", "call_construct": "method", "argument_count": 1}


def test_a_call_of_a_parameter_is_no_call_of_a_declaration(tmp_path: Path) -> None:
    """``f(1)`` with ``f`` a parameter: no edge and no stub, though the file
    declares no ``f`` and the repository may (no stub fact says "a local
    value")."""
    result = _analyze(tmp_path, {"Scopes.scala": _SCOPES})
    assert [e for e in _calls(result, "Svc.go") if e.line == 19] == []


def test_a_call_scala_scoping_does_not_settle_is_reported(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"Main.scala": (
        "package app\n\n"
        "class Main extends Base {\n"
        "  def go(s: Svc, xs: Seq[Int]): Unit = {\n"
        "    inherited(1)\n"
        "    this.alsoInherited()\n"
        "    super.save(1, 2)\n"
        "    s.run()\n"
        "    Util.helper(3)\n"
        "    lib.Util.helper()\n"
        "    xs.map(identity)\n"
        "    xs map identity\n"
        "    xs.fold[Int](0)(_ + _)\n"
        "    generic[Int](1, 2)\n"
        "    take(xs: _*)\n"
        "    block { 1 }\n"
        "    System.err.println(1)\n"
        "    take(xs*)\n"
        "    two(1, /* why */ 2)\n"
        "  }\n"
        "}\n"
    )})
    edges = _calls(result, "Main.go")
    assert _facts(_line(edges, 18)) == {"enclosing_class": "Main"}
    assert _facts(_line(edges, 19)) == {"enclosing_class": "Main", "argument_count": 2}
    assert _facts(_line(edges, 5)) == {"enclosing_class": "Main", "argument_count": 1}
    assert (_line(edges, 5).meta or {})["enclosing_class_id"] == next(
        s.id for s in result.symbols if s.name == "Main")
    assert _facts(_line(edges, 6)) == {
        "enclosing_class": "Main", "call_construct": "method", "argument_count": 0}
    assert _facts(_line(edges, 7)) == {
        "enclosing_class": "Main", "super_receiver": True, "call_construct": "method",
        "argument_count": 2}
    assert _facts(_line(edges, 8)) == {
        "receiver_type_hint": "Svc", "call_construct": "method", "argument_count": 0}
    assert _facts(_line(edges, 9)) == {
        "qualifier": "Util", "call_construct": "method", "argument_count": 1}
    assert _facts(_line(edges, 10)) == {
        "qualifier": "lib.Util", "call_construct": "method", "argument_count": 0}
    assert _facts(_line(edges, 11)) == {"call_construct": "method", "argument_count": 1}
    assert _facts(_line(edges, 12)) == {"call_construct": "method", "argument_count": 1}
    assert _facts(_line(edges, 13)) == {"call_construct": "method", "argument_count": 1}
    assert _facts(_line(edges, 14)) == {"enclosing_class": "Main", "argument_count": 2}
    assert _facts(_line(edges, 15)) == {"enclosing_class": "Main"}
    assert _facts(_line(edges, 16)) == {"enclosing_class": "Main", "argument_count": 1}
    stdio = _line(edges, 17)
    assert _facts(stdio) == {
        "receiver_type_hint": "java.io.PrintStream", "call_construct": "method",
        "argument_count": 1}
    assert (stdio.meta or {})["io_target_kind"] == "std_stream"


def test_a_construction_is_an_instantiates_stub_of_the_type_as_written(
    tmp_path: Path,
) -> None:
    result = _analyze(tmp_path, {"Main.scala": (
        "object Main {\n"
        "  def go(): Unit = {\n"
        "    new Foo(1)\n"
        "    new a.b.Bar[Int](1, 2) {}\n"
        "    new Baz with Qux\n"
        "    new { val x = 1 }\n"
        "  }\n"
        "}\n"
    )})
    edges = _calls(result, "Main.go", "instantiates")
    assert {(e.meta or {})["callee_name"]: (e.meta or {})["argument_count"] for e in edges} == {
        "Foo": 1, "a.b.Bar": 2, "Baz": 0}
    assert all(not e.is_resolved for e in edges)


def test_a_bare_call_that_names_a_type_is_reported(tmp_path: Path) -> None:
    """``Foo(x)`` (a case class's or a companion's ``apply``): a bare stub
    with its argument count; the shared pass says what ``Foo`` is."""
    result = _analyze(tmp_path, {
        "Other.scala": "package other\n\ncase class Far(x: Int)\n",
        "Main.scala": (
            "package app\n\ncase class Near(x: Int)\n"
            "object Main {\n  def go(): Unit = {\n    Near(1)\n    Far(2)\n  }\n}\n"
        ),
    })
    edges = _calls(result, "Main.go")
    assert _facts(_line(edges, 6)) == {"enclosing_class": "Main", "argument_count": 1}
    assert _facts(_line(edges, 7)) == {"enclosing_class": "Main", "argument_count": 1}


def test_a_member_of_a_same_file_object_through_an_import(tmp_path: Path) -> None:
    """``import EitherK.*`` in the class's body brings the companion's
    ``leftc``; an import in a nearer scope than a declaration wins."""
    result = _analyze(tmp_path, {"E.scala": (
        "package cats\n\n"
        "def leftc(x: Int): Int = 0\n"
        "final case class EitherK(run: Int) {\n"
        "  import EitherK.*\n"
        "  import EitherK.{rightc => r}\n"
        "  def t(): Int = leftc(1) + r(2)\n"
        "}\n"
        "object EitherK {\n  def leftc(x: Int): Int = x\n  def rightc(x: Int): Int = x\n}\n"
    )})
    edges = _calls(result, "EitherK.t")
    assert sorted(_bound(e) for e in edges) == [
        ("EitherK.leftc", "import"), ("EitherK.rightc", "import")]


def test_this_in_a_secondary_constructor(tmp_path: Path) -> None:
    """``this(..)`` calls another ``def this`` by count, else the primary
    constructor, which has no symbol: no edge."""
    result = _analyze(tmp_path, {"C.scala": (
        "class C(x: Int) {\n"
        "  def this(s: String) = this(1)\n"
        "  def this(a: Int, b: Int) = this(\"s\")\n"
        "}\n"
    )})
    first, second = sorted(
        (s for s in result.symbols if s.kind == "constructor"), key=lambda s: s.span.start_line)
    calls = lambda s: [e.dst for e in result.edges if e.edge_type == "calls" and e.src == s.id]  # noqa: E731
    assert calls(first) == []
    assert calls(second) == [first.id]


def test_a_type_its_declaring_file_wrote_bare_is_read_as_that_declaration() -> None:
    """The return-type registry hands a type to every caller: written as the
    declaring file wrote it (``CommandExchange``, through ``import
    sbt.internal.*``) it named nothing in a caller that imports otherwise."""
    context = _TypeContext(opened=("sbt",), wildcards=("sbt.internal", "util"))
    declared = {"sbt.internal.CommandExchange", "sbt.util.Two", "sbt.Two", "sbt.Own"}
    assert _qualified_in_context("CommandExchange", context, declared) == (
        "sbt.internal.CommandExchange")
    assert _qualified_in_context("Own", context, declared) == "sbt.Own"
    assert _qualified_in_context("Two", context, declared) == "Two"  # two fit
    assert _qualified_in_context("String", context, declared) == "String"
    assert _qualified_in_context("a.B", context, declared) == "a.B"
    nested = {"sbt.Own", "sbt.Own.In", "x.Y"}
    assert _qualified_in_context("Own.In", context, nested) == "sbt.Own.In"
    assert _qualified_in_context("x.Y", context, nested) == "x.Y"  # a full name


def test_a_registry_type_reaches_a_caller_that_does_not_import_it(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "sbt/internal/Ex.scala": "package sbt.internal\n\nclass Ex { def ping(): Int = 1 }\n",
        "sbt/Main.scala": (
            "package sbt\n\nimport sbt.internal.*\n\n"
            "object Main { lazy val exchange = new Ex() }\n"
        ),
        "sbt/Use.scala": "package sbt\n\nobject Use {\n  def go(): Unit = Main.exchange.ping()\n}\n",
    })
    assert _facts(_one(_calls(result, "Use.go"), "ping"))["receiver_type_hint"] == "sbt.internal.Ex"


# ---------------------------------------------- through the shared pass

def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", files)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _resolved(data: dict[str, Any], caller: str, callee: str,
              edge_type: str = "calls") -> list[tuple[str, str]]:
    """(target's qualified name, mark) of each resolved edge from ``caller``
    to a declaration whose short name is ``callee``."""
    nodes = {n["id"]: n for n in data["nodes"]}
    return sorted(
        (nodes[e["dst"]].get("qualified_name") or "", (e.get("meta") or {}).get("resolved_by"))
        for e in data["edges"]
        if e["type"] == edge_type and e.get("is_resolved")
        and not (e.get("meta") or {}).get("superseded_by")
        and nodes.get(e["src"], {}).get("name") == caller
        and e["dst"] in nodes and nodes[e["dst"]]["name"].rsplit(".", 1)[-1] == callee
    )


_UTILS = {
    "util/Util.scala": "package util\n\nobject Util {\n  def helper(): Int = 1\n}\n",
    "decoy/Util.scala": "package decoy\n\nobject Util {\n  def helper(): Int = 2\n}\n",
}


def test_end_to_end_a_call_through_an_import_of_an_object_member(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_UTILS, "app/Main.scala": (
        "package app\n\nimport util.Util.helper\n\n"
        "object Main {\n  def go(): Int = helper()\n}\n"
    )})
    assert _resolved(data, "Main.go", "helper") == [("util.Util.helper", "import")]


def test_end_to_end_a_qualified_call_reaches_the_object_the_file_means(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_UTILS, "app/Main.scala": (
        "package app\n\nimport util.Util\n\n"
        "object Main {\n  def go(): Int = Util.helper()\n"
        "  def full(): Int = decoy.Util.helper()\n}\n"
    )})
    assert _resolved(data, "Main.go", "helper") == [("util.Util.helper", "qualified")]
    assert _resolved(data, "Main.full", "helper") == [("decoy.Util.helper", "qualified")]


_CONNS = {
    "model/Conn.scala": "package model\n\nclass Conn {\n  def open(): Unit = {}\n}\n",
    "legacy/Conn.scala": "package legacy\n\nclass Conn {\n  def open(): Unit = {}\n}\n",
}


def test_end_to_end_a_typed_receiver_reaches_its_imported_type(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_CONNS, "app/Main.scala": (
        "package app\n\nimport model.Conn\n\n"
        "class Main {\n  def run(c: Conn): Unit = c.open()\n}\n"
    )})
    assert _resolved(data, "Main.run", "open") == [("model.Conn.open", "receiver_type")]


def test_end_to_end_a_call_and_a_construction_of_the_callers_own_package(
    tmp_path: Path,
) -> None:
    data = _map(tmp_path, {
        **_CONNS,
        "legacy/Fns.scala": "package legacy\n\ndef build(): Int = 1\n",
        "model/Fns.scala": "package model\n\ndef build(): Int = 2\n",
        "legacy/Use.scala": (
            "package legacy\n\nobject Use {\n"
            "  def make(): Unit = {\n    build()\n    new Conn()\n  }\n}\n"
        ),
    })
    assert _resolved(data, "Use.make", "build") == [("legacy.build", "same_module")]
    assert _resolved(data, "Use.make", "Conn", "instantiates") == [("legacy.Conn", "same_module")]


def test_end_to_end_an_untyped_receiver_and_a_library_name_stay_unresolved(
    tmp_path: Path,
) -> None:
    """The name step is off for Scala: ``x.open()`` on an untyped ``x`` is not
    bound to a repository ``open``, and ``xs.map(f)`` (a library collection)
    is not bound to the repository's one ``map``."""
    data = _map(tmp_path, {
        **_CONNS,
        "lib/Mapper.scala": "package lib\n\nclass Mapper {\n  def map(f: Int): Int = f\n}\n",
        "app/Main.scala": (
            "package app\n\nobject Main {\n"
            "  def go(x: Any, xs: List[Int]): Unit = {\n"
            "    x.open()\n    xs.map(identity)\n  }\n}\n"
        ),
    })
    assert _resolved(data, "Main.go", "open") == []
    assert _resolved(data, "Main.go", "map") == []


def test_end_to_end_a_super_call_reaches_the_parent(tmp_path: Path) -> None:
    data = _map(tmp_path, {
        "base/Base.scala": "package base\n\nclass Base {\n  def save(): Unit = {}\n}\n",
        "decoy/Base.scala": "package decoy\n\nclass Base {\n  def save(): Unit = {}\n}\n",
        "app/Repo.scala": (
            "package app\n\nimport base.Base\n\n"
            "class Repo extends Base {\n  override def save(): Unit = super.save()\n}\n"
        ),
    })
    assert _resolved(data, "Repo.save", "save") == [("base.Base.save", "own_type")]


@pytest.mark.parametrize("order", ["model", "legacy"])
def test_end_to_end_a_bare_call_in_a_companion_class_walks_the_class_not_the_object(
    tmp_path: Path, order: str,
) -> None:
    """A class and its companion object share a qualified name: the stub's
    ``enclosing_class_id`` (by position) says which one's body holds the
    call, so an inherited ``open`` is not the companion's own ``open``."""
    data = _map(tmp_path, {
        **_CONNS,
        "app/Thing.scala": (
            "package app\n\nimport " + order + ".Conn\n\n"
            "class Thing extends Conn {\n  def go(): Unit = open()\n}\n"
            "object Thing {\n  def open(): Unit = {}\n}\n"
        ),
    })
    assert _resolved(data, "Thing.go", "open") == [(f"{order}.Conn.open", "own_type")]


def test_end_to_end_a_bare_call_that_names_a_type(tmp_path: Path) -> None:
    """``Conn(1)`` (a case class's ``apply``) in package ``legacy`` is
    ``legacy.Conn``; one imported by name is the import's; one of a package
    the file neither is in nor imports stays open."""
    data = _map(tmp_path, {
        "model/Conn.scala": "package model\n\ncase class Conn(x: Int)\n",
        "legacy/Conn.scala": "package legacy\n\ncase class Conn(x: Int)\n",
        "other/Far.scala": "package other\n\ncase class Far(x: Int)\n",
        "legacy/Use.scala": "package legacy\n\nobject Use {\n  def make(): Unit = { Conn(1); Far(2) }\n}\n",
        "app/Imp.scala": (
            "package app\n\nimport model.Conn\n\nobject Imp {\n  def make(): Unit = Conn(1)\n}\n"
        ),
    })
    assert _resolved(data, "Use.make", "Conn") == [("legacy.Conn", "same_module")]
    assert _resolved(data, "Use.make", "Far") == []
    assert _resolved(data, "Imp.make", "Conn") == [("model.Conn", "import")]


@pytest.mark.parametrize("target,imports,receiver", [
    ("package build\n\nobject Process { def f(): Int = 1 }\n", "import build.Process", "Process"),
    ("package build\n\nobject Process { def f(): Int = 1 }\n", "import _root_.build.Process", "Process"),
    ("package a.b\n\nobject Process { def f(): Int = 1 }\n",
     "import a.{b => bb}\nimport bb.Process", "Process"),
    ("package org.x\n\nobject Process {\n  class Inner { def f(): Int = 1 }\n}\n",
     "import org.x.Process.Inner", "Inner"),
    ("package a {\n  object Process { def f(): Int = 1 }\n}\npackage b {\n  object Q\n}\n",
     "import a.Process", "Process"),
    ("object Process { def f(): Int = 1 }\n", "import Process", "Process"),
], ids=["the-import-names-it", "rooted", "through-an-earlier-import", "a-type-nested-in-an-object",
        "a-file-of-two-packages", "a-one-name-import"])
def test_a_qualifier_the_file_imports_from_the_repository_keeps_the_placeholder_slot(
    tmp_path: Path, target: str, imports: str, receiver: str,
) -> None:
    """The module slot of a stub names a LIBRARY owner only: a qualifier the
    file imports from a path of the repository keeps ``external`` (the import
    is read the ways Scala reads it: as written, rooted, through an earlier
    import, through an object), and the linker reads the table for it. A
    library import fills the slot."""
    result = _analyze(tmp_path, {
        "lib/Target.scala": target,
        "app/Main.scala": f"package app\n\n{imports}\n\nobject Main {{\n  def go(): Int = {receiver}.f()\n}}\n",
    })
    stub = _one(_calls(result, "Main.go"), "f")
    assert stub.dst == "scala:external:0-0:f:unresolved", stub.dst
    assert _facts(stub)["qualifier"] == receiver
    library = _analyze(tmp_path / "lib2", {"app/Main.scala": (
        "package app\n\nimport scala.sys.process.Process\n\n"
        "object Main {\n  def go(): Int = Process.f()\n}\n")})
    assert _one(_calls(library, "Main.go"), "f").dst == "scala:scala.sys.process.Process:0-0:f:unresolved"
