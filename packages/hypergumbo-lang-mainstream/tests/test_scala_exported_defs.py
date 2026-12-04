# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which Scala defs are public API (``is_exported``).

Scala is public by default, as Kotlin is: a ``def`` is part of its
library's API unless it, or a type it is declared in, is ``private`` or
``protected`` (with or without a qualifier: ``private[pkg]`` is not visible to
a user of the library), and unless it is local. Local means anything that is
not a member of a named type or a top-level definition: a def in a def's body,
in a block, in a lambda, and a member of an anonymous class
(``new T { def m = .. }``), which has no name a caller outside could write.

``dead-code-maybe`` seeds its walk from exported symbols by default, so the
flag decides whether an uncalled def of a library is listed as dead.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.scala import analyze_scala


def _callables(tmp_path: Path, source: str) -> dict[str, Symbol]:
    (tmp_path / "A.scala").write_text(source)
    result = analyze_scala(tmp_path)
    found = {s.name: s for s in result.symbols if s.kind in ("function", "method")}
    assert found, "the fixture produced no callable: every assertion would be vacuous"
    return found


def test_a_member_def_is_exported_unless_private_or_protected(tmp_path: Path) -> None:
    found = _callables(
        tmp_path,
        "package a.b\n"
        "class Service {\n"
        "  def open = 1\n"
        "  final def sealedOpen = 1\n"
        "  override def toString = \"\"\n"
        "  implicit def conv(i: Int): Service = null\n"
        "  private def hidden = 2\n"
        "  protected def forSubclasses = 3\n"
        "  private[b] def packageOnly = 4\n"
        "}\n",
    )
    assert found["Service.open"].is_exported is True
    assert found["Service.sealedOpen"].is_exported is True
    assert found["Service.toString"].is_exported is True
    assert found["Service.conv"].is_exported is True
    assert found["Service.hidden"].is_exported is False
    assert found["Service.forSubclasses"].is_exported is False
    assert found["Service.packageOnly"].is_exported is False


def test_members_of_objects_traits_enums_and_givens(tmp_path: Path) -> None:
    found = _callables(
        tmp_path,
        "object Tools { def inObject = 1 }\n"
        "trait Shape { def area: Int; def describe = \"\" }\n"
        "enum Color:\n"
        "  case Red\n"
        "  def inEnum = 1\n"
        "given ord: Ordering[Int] with\n"
        "  def compare(a: Int, b: Int) = 0\n",
    )
    assert found["Tools.inObject"].is_exported is True
    # An abstract member is as much API as a concrete one.
    assert found["Shape.area"].is_exported is True
    assert found["Shape.describe"].is_exported is True
    for name, symbol in found.items():
        if name.endswith(("inEnum", "compare")):
            assert symbol.is_exported is True, name
    assert any(name.endswith("inEnum") for name in found)
    assert any(name.endswith("compare") for name in found)


def test_top_level_package_and_extension_defs(tmp_path: Path) -> None:
    found = _callables(
        tmp_path,
        "package a\n"
        "package c {\n"
        "  object InPackage { def nested = 1 }\n"
        "}\n"
        "def topLevel(x: Int) = x\n"
        "private def topHidden = 1\n"
        "extension (s: String)\n"
        "  def shout: String = s\n",
    )
    assert found["InPackage.nested"].is_exported is True
    assert found["topLevel"].is_exported is True
    assert found["topHidden"].is_exported is False
    assert found["shout"].is_exported is True


def test_a_def_in_a_private_type_is_not_exported(tmp_path: Path) -> None:
    found = _callables(
        tmp_path,
        "package a.b\n"
        "private class Hidden { def inHidden = 1 }\n"
        "private[b] object Scoped { def inScoped = 1 }\n"
        "object Outer {\n"
        "  private class Inner { def inInner = 1 }\n"
        "  class Open { def inOpen = 1 }\n"
        "}\n",
    )
    assert found["Hidden.inHidden"].is_exported is False
    assert found["Scoped.inScoped"].is_exported is False
    assert found["Inner.inInner"].is_exported is False
    assert found["Open.inOpen"].is_exported is True


def test_a_local_def_is_not_exported(tmp_path: Path) -> None:
    found = _callables(
        tmp_path,
        "class Host {\n"
        "  def outer = { def inBody = 1; inBody }\n"
        "  val held = { def inBlock = 1; inBlock }\n"
        "  val fn = (x: Int) => { def inLambda = x; inLambda }\n"
        "  def localType = { class Local { def inLocalType = 1 }; 0 }\n"
        "}\n",
    )
    assert found["Host.outer"].is_exported is True
    assert found["Host.localType"].is_exported is True
    local = {name: s for name, s in found.items()
             if name.rsplit(".", 1)[-1] in ("inBody", "inBlock", "inLambda", "inLocalType")}
    assert len(local) == 4, sorted(found)
    for name, symbol in local.items():
        assert symbol.is_exported is False, name


def test_a_member_of_an_anonymous_class_is_not_exported(tmp_path: Path) -> None:
    """``new T { def m = .. }`` has no name a caller outside could write: its
    members are reached through ``T``, which is a matter for the call graph
    and not for the export flag."""
    found = _callables(
        tmp_path,
        "trait Show { def show: String }\n"
        "object Instances {\n"
        "  val forInt = new Show { def show = \"int\"; def extra = 1 }\n"
        "  def make: Show = new Show { def show = \"made\" }\n"
        "}\n",
    )
    assert found["Show.show"].is_exported is True
    assert found["Instances.make"].is_exported is True
    anonymous = [s for name, s in found.items() if name.rsplit(".", 1)[-1] == "extra"]
    assert len(anonymous) == 1, sorted(found)
    assert anonymous[0].is_exported is False


def test_a_secondary_constructor_stays_exported(tmp_path: Path) -> None:
    (tmp_path / "A.scala").write_text(
        "class Foo(val x: Int) {\n  def this() = this(0)\n}\n")
    result = analyze_scala(tmp_path)
    constructors = [s for s in result.symbols if s.kind == "constructor"]
    assert len(constructors) == 1
    assert constructors[0].is_exported is True
