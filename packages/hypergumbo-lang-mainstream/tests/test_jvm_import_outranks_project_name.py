# SPDX-License-Identifier: AGPL-3.0-or-later
"""An explicit import outranks a same-named project symbol elsewhere (WI-tipoh).

The scala and kotlin analyzers resolve a call by the callee's simple name across
the whole project, so the file's own import has to take part. Without it, a file
that imports ``scala.sys.process.Process`` and calls ``Process(cmd).!`` binds to
an unrelated test suite's ``case class Process`` or a build directory's ``object
Process``, and a kotlin ``import java.io.File`` then ``File("x")`` binds to a
project ``class File``. The edge is false, and the launch never reaches the
catalogue.

Every test runs the production analyzer on real files. REACH comes first: a
fixture that emitted no call edge would pass every negative control.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.io_boundary import classify_call, load_catalog
from hypergumbo_lang_mainstream.jvm_implicit_imports import imported_elsewhere


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


def _calls(result, name: str, types: tuple[str, ...] = ("calls",)) -> list:
    """Every edge of ``types`` whose dst names ``name`` (a project symbol's
    name may be qualified by its type: ``Launcher.start``)."""
    by_id = {s.id for s in result.symbols}
    edges = [e for e in result.edges if e.edge_type in types
             and e.dst.split(":")[-2].split(".")[-1] == name]
    return [(e, e.dst in by_id) for e in edges]


_SCALA_PROJECT_PROCESS = """\
package build

object Process {
  def apply(s: String): Int = 0
}
"""


class TestScala:
    def _analyze(self, tmp_path: Path, caller: str):
        from _scala_linked import analyze_and_link as analyze_scala  # ADR-0064: the linkers bind

        return analyze_scala(_write(tmp_path, {
            "project/Process.scala": _SCALA_PROJECT_PROCESS,
            "bin/TestScripts.scala": caller,
        }))

    def test_an_imported_stdlib_process_is_not_the_project_object(self, tmp_path: Path) -> None:
        """A selector import, and a project object named Process in the build
        directory."""
        result = self._analyze(tmp_path, """\
package dotty.tools.scripting

import scala.sys.process.{Process, ProcessLogger}

object TestScripts {
  def run(script: String): Unit = { Process(script).! }
}
""")
        calls = _calls(result, "Process")
        assert calls, "reach: the call must be emitted"
        assert not any(resolved for _, resolved in calls), [e.dst for e, _ in calls]
        (edge, _), = calls
        assert edge.dst == "scala:scala.sys.process.Process:0-0:Process:unresolved"
        prim = classify_call({"scala": load_catalog("scala")}, edge.dst, edge.meta,
                             dst_ref=edge.dst_ref)
        assert prim is not None and prim.module == "scala.sys.process.Process"

    def test_the_explicit_apply_on_the_import_is_not_the_project_object(
            self, tmp_path: Path) -> None:
        result = self._analyze(tmp_path, """\
package tools

import scala.sys.process.Process

object T {
  def run(c: String): Unit = { Process.apply(c) }
}
""")
        calls = _calls(result, "apply")
        assert calls, "reach"
        assert not any(resolved for _, resolved in calls), [e.dst for e, _ in calls]
        assert calls[0][0].dst == "scala:scala.sys.process.Process:0-0:apply:unresolved"

    def test_a_typed_value_of_the_imported_type_is_not_the_project_object(
            self, tmp_path: Path) -> None:
        from _scala_linked import analyze_and_link as analyze_scala  # ADR-0064: the linkers bind

        result = analyze_scala(_write(tmp_path, {
            "project/Process.scala": "package build\n\nclass Process {\n  def run(): Int = 0\n}\n",
            "bin/T.scala": """\
package tools

import scala.sys.process.Process

object T {
  def go(p: Process): Unit = { p.run() }
}
""",
        }))
        calls = _calls(result, "run")
        assert calls, "reach"
        assert not any(resolved for _, resolved in calls), [e.dst for e, _ in calls]
        assert calls[0][0].dst == "scala:scala.sys.process.Process:0-0:run:unresolved"

    @pytest.mark.parametrize("imports", [
        "import build.Process",
        "import build.{Process => Process}",
    ], ids=["import-of-the-project-path", "selector"])
    def test_the_project_object_still_resolves(self, tmp_path: Path, imports: str) -> None:
        """The control. An import that names the project's own path keeps the
        in-project edge. (With no import at all, ``Process`` of package
        ``build`` is not visible from package ``tools``, so the call stays
        open rather than bound by a name lookup among everything; ADR-0064.)"""
        result = self._analyze(tmp_path, f"""\
package tools

{imports}

object T {{
  def run(c: String): Unit = {{ Process(c) }}
}}
""")
        calls = _calls(result, "Process")
        assert any(resolved for _, resolved in calls), [e.dst for e, _ in calls]

    @pytest.mark.parametrize("package,imports,resolves", [
        ("org.apache.pekko.actor", "import org.apache.pekko\nimport pekko.util.OptionVal", True),
        ("org.apache.pekko\npackage actor", "import util.OptionVal", True),
        ("org.apache.pekko.actor", "import util.OptionVal", False),
        ("org.apache.pekko.actor", "import _root_.org.apache.pekko.util.OptionVal", True),
        ("org.apache.pekko.actor", "import _root_.pekko.util.OptionVal", False),
        ("com.elsewhere", "import other.util.OptionVal", False),
    ], ids=["through-an-import-of-the-package", "relative-to-a-chained-clause",
            "a-single-clause-opens-its-package-only", "root-absolute",
            "root-is-not-relative", "another-package-tree"])
    def test_a_relative_import_resolves_against_the_enclosing_packages(
            self, tmp_path: Path, package: str, imports: str, resolves: bool) -> None:
        """A Scala import's first name is looked up like any name: ``import
        util.OptionVal`` under chained clauses ``package org.apache.pekko`` /
        ``package actor`` names ``org.apache.pekko.util.OptionVal``, and Pekko's
        own ``import org.apache.pekko`` makes ``import pekko.util.OptionVal``
        name it too. A single clause ``package org.apache.pekko.actor`` opens
        that package only, so ``util`` there is ``scala.util`` (ADR-0064: the
        table places the path; accepting any trailing run of the package
        would read it as ``org.apache.pekko.util``). A ``_root_`` path outside
        the symbol's package, and another package tree, stay refused."""
        from _scala_linked import analyze_and_link as analyze_scala  # ADR-0064: the linkers bind

        result = analyze_scala(_write(tmp_path, {
            "a/OptionVal.scala": "package org.apache.pekko.util\n\n"
                                 "object OptionVal {\n  def apply(s: String): Int = 0\n}\n",
            "b/T.scala": f"package {package}\n\n{imports}\n\n"
                         "object T {\n  def run(c: String): Unit = { OptionVal(c) }\n}\n",
        }))
        calls = _calls(result, "OptionVal")
        assert calls, "reach"
        assert any(resolved for _, resolved in calls) is resolves, [e.dst for e, _ in calls]

    @pytest.mark.parametrize("target,imports,call", [
        ("package org.apache.spark.sql.catalyst.analysis\n\nobject TypeCheckResult {\n"
         "  case class DataTypeMismatch(s: String)\n}\n",
         "import org.apache.spark.sql.catalyst.analysis.TypeCheckResult.DataTypeMismatch",
         "DataTypeMismatch(c)"),
        ("package org.apache.spark.sql.catalyst\n\npackage object util {\n"
         "  def truncatedString(s: String): String = s\n}\n",
         "import org.apache.spark.sql.catalyst.util.truncatedString",
         "truncatedString(c)"),
        # A second ``hl`` makes the resolver choose by the import (its
        # path-hint branch), as several same-named definitions in a project do. A lone
        # suffix match to a method is deferred before any import is read.
        ("package dotty.tools.dotc.core\n\nobject SymDenotations {\n"
         "  class SymDenotation(x: String)\n}\n",
         "import dotty.tools.dotc.core.SymDenotations\nimport SymDenotations.SymDenotation",
         "SymDenotation(c)"),
        ("package dotty.tools.dotc.core\n\nobject SymDenotations {\n"
         "  class SymDenotation(x: String) {\n    def is(f: String): Boolean = true\n  }\n}\n",
         "import dotty.tools.dotc.core.SymDenotations\nimport SymDenotations.SymDenotation",
         "d.is(c)"),
        ("package scala.collection.mutable\n\nclass AnyRefMap(x: String) {\n"
         "  def get(k: String): Int = 0\n}\n",
         "import scala.collection.{mutable => cm}\nimport cm.{AnyRefMap, HashMap}",
         "val m: AnyRefMap = null; m.get(c)"),
        ("package dotty.tools.dotc.printing\n\nobject Formatting {\n"
         "  def hl(s: String): String = s\n}\nobject Other {\n"
         "  def hl(s: String): String = s\n}\n",
         "import Formatting.hl",
         "hl(c)"),
    ], ids=["nested-type-in-an-object", "package-object-member",
            "relative-to-an-object-in-scope", "a-member-of-the-imported-type",
            "through-a-renamed-import", "relative-to-a-type"])
    def test_a_name_the_symbol_spells_differently_still_resolves(
            self, tmp_path: Path, target: str, imports: str, call: str) -> None:
        """The symbol's name omits its enclosing object, or its package omits
        the package object. Comparing the import to an exact
        ``<package>.<name>`` would withhold correct edges in both shapes.
        (ADR-0064: a call the analyzer reports, the linkers bind through the
        file's table; its stub stays beside the bound edge.)"""
        from _scala_linked import analyze_and_link

        result = analyze_and_link(_write(tmp_path, {
            "a/Target.scala": target,
            "b/T.scala": f"package dotty.tools.dotc.printing\n\n{imports}\n\n"
                         f"object T {{\n  def run(c: String, d: SymDenotation): Unit = {{ {call} }}\n}}\n",
        }))
        name = call.rsplit(";", 1)[-1].split("(")[0].split(".")[-1]
        calls = _calls(result, name)
        bound = [e.dst for e, resolved in calls if resolved]
        assert bound and all(":a/Target.scala:" in dst for dst in bound), [e.dst for e, _ in calls]

    def test_a_block_scoped_import_applies_only_inside_its_block(self, tmp_path: Path) -> None:
        """An import inside ONE block (``import scala.concurrent.Promise`` in a
        single test, ``zio.Promise`` everywhere else in the file) governs only
        that block. The stub outside it does not carry the block's import in
        its module slot. The table the linkers read is one per file and holds
        the block's import too (ADR-0064's gap: an import in force over part
        of a file), so the call outside stays OPEN rather than bound
        in-project."""
        from _scala_linked import analyze_and_link as analyze_scala  # ADR-0064: the linkers bind

        result = analyze_scala(_write(tmp_path, {
            "a/Process.scala": _SCALA_PROJECT_PROCESS,
            "b/T.scala": """\
package build

object T {
  def inside(c: String): Unit = {
    import scala.sys.process.Process
    Process(c)
  }
  def outside(c: String): Unit = { Process(c) }
}
""",
        }))
        calls = _calls(result, "Process")
        by_line = {line: sorted(e.dst for e, _ in calls if e.line == line) for line in (6, 8)}
        assert {e.line for e, _ in calls} == {6, 8}, by_line  # reach
        assert by_line[6] == ["scala:scala.sys.process.Process:0-0:Process:unresolved"], by_line
        assert by_line[8] == ["scala:external:0-0:Process:unresolved"], by_line

    @pytest.mark.parametrize("target,resolves", [
        ("package org.x {\n  object Process {\n    def apply(s: String): Int = 0\n  }\n}\n", False),
        ("package org.x {\n  object Process {\n    def apply(s: String): Int = 0\n  }\n}\n"
         "package org.y {\n  object Other\n}\n", False),
    ], ids=["one-braced-package-is-known", "two-braced-packages-are-unknown"])
    def test_a_braced_package(self, tmp_path: Path, target: str, resolves: bool) -> None:
        """A braced ``package a { ... }`` names the package of what it encloses.
        The caller imports ``other.Process``, which no file declares: the
        call is the library's whether the project's ``Process`` sits in one
        braced package or beside another. A file of two braced packages has
        no single file package; were its symbols then never refused, the
        second case would bind (ADR-0064)."""
        from _scala_linked import analyze_and_link as analyze_scala  # ADR-0064: the linkers bind

        result = analyze_scala(_write(tmp_path, {
            "a/Process.scala": target,
            "b/T.scala": "package tools\n\nimport other.Process\n\n"
                         "object T {\n  def run(c: String): Unit = { Process(c) }\n}\n",
        }))
        calls = _calls(result, "Process")
        assert calls, "reach"
        assert any(resolved for _, resolved in calls) is resolves, [e.dst for e, _ in calls]

    def test_chained_package_clauses_make_one_package(self, tmp_path: Path) -> None:
        """``package org.apache.spark`` then ``package sql`` is org.apache.spark.sql."""
        from _scala_linked import analyze_and_link as analyze_scala  # ADR-0064: the linkers bind

        result = analyze_scala(_write(tmp_path, {
            "a/Process.scala": "package org.apache.spark\npackage sql\n\n"
                               "object Process {\n  def apply(s: String): Int = 0\n}\n",
            "b/T.scala": "package other\n\nimport org.apache.spark.sql.Process\n\n"
                         "object T {\n  def run(c: String): Unit = { Process(c) }\n}\n",
        }))
        calls = _calls(result, "Process")
        assert any(resolved for _, resolved in calls), [e.dst for e, _ in calls]


_KOTLIN_PROJECT = """\
package dev.acme.model

class File(val name: String)

object Launcher {
    fun start(cmd: String): Int = 0
}

fun launch(cmd: String): Int = 0
"""


class TestKotlin:
    def _analyze(self, tmp_path: Path, caller: str):
        from _kotlin_linked import analyze_and_link

        return analyze_and_link(_write(tmp_path, {
            "a/Model.kt": _KOTLIN_PROJECT, "b/Use.kt": caller}))

    def test_an_imported_jdk_class_is_not_the_project_class(self, tmp_path: Path) -> None:
        result = self._analyze(tmp_path, """\
package dev.acme.cli

import java.io.File

class Use {
    fun make(): Any = File("x")
}
""")
        calls = _calls(result, "File")
        assert calls, "reach"
        assert not any(resolved for _, resolved in calls), [e.dst for e, _ in calls]
        assert calls[0][0].dst == "kotlin:java.io.File:0-0:File:unresolved"

    def test_an_imported_function_is_not_the_project_function(self, tmp_path: Path) -> None:
        result = self._analyze(tmp_path, """\
package dev.acme.cli

import org.other.launch

class Use {
    fun go(): Int = launch("ls")
}
""")
        calls = _calls(result, "launch")
        assert calls, "reach"
        assert not any(resolved for _, resolved in calls), [e.dst for e, _ in calls]

    def test_an_imported_object_is_not_the_project_object(self, tmp_path: Path) -> None:
        result = self._analyze(tmp_path, """\
package dev.acme.cli

import org.other.Launcher

class Use {
    fun go(): Int = Launcher.start("ls")
}
""")
        calls = _calls(result, "start")
        assert calls, "reach"
        assert not any(resolved for _, resolved in calls), [e.dst for e, _ in calls]
        assert calls[0][0].dst == "kotlin:org.other.Launcher:0-0:start:unresolved"

    @pytest.mark.parametrize("imports,bound", [
        ("import dev.acme.model.File\nimport dev.acme.model.launch\nimport dev.acme.model.Launcher",
         True),
        ("", False),
    ], ids=["import-of-the-project-path", "no-import"])
    def test_the_project_symbols_still_resolve(self, tmp_path: Path, imports: str, bound: bool) -> None:
        """Imported, the project's ``File``, ``launch`` and ``Launcher`` are the
        callees. Not imported, they are not visible from ``dev.acme.cli`` (the
        code would not compile against them): the calls stay unresolved rather
        than bound by a name lookup among the run's declarations (ADR-0064)."""
        result = self._analyze(tmp_path, f"""\
package dev.acme.cli

{imports}

class Use {{
    fun make(): Any = File("x")
    fun go(): Int = launch("ls")
    fun run(): Int = Launcher.start("ls")
}}
""")
        for name in ("File", "launch", "start"):
            # ``File("x")`` is a construction: its edge is ``instantiates`` (WI-bajik).
            calls = _calls(result, name, ("calls", "instantiates"))
            assert calls, (name, "reach")
            assert any(resolved for _, resolved in calls) is bound, (name, [e.dst for e, _ in calls])


@pytest.mark.parametrize("imported", ["org.apache.spark.util", "org.apache.spark.sql.util"])
def test_a_scala_import_of_a_project_path_keeps_the_placeholder_slot(
        tmp_path: Path, imported: str) -> None:
    """A file imports ``org.apache.spark.util.Utils`` while the name-keyed
    registry holds another project ``Utils``. The import still names a project
    type, so the call keeps the ``external`` placeholder the Tier-2 linkers
    resolve from (WI-kilap); reading the mismatch as "not a project type" would
    move such slots to the import path. Both imports are tried: the registry
    keeps ONE ``Utils``, so one of the two contradicts it, whichever it keeps."""
    from hypergumbo_lang_mainstream.scala import analyze_scala

    result = analyze_scala(_write(tmp_path, {
        "a/Utils.scala": "package org.apache.spark.util\n\nobject Utils {\n  def one(): Int = 1\n}\n",
        "b/Utils.scala": "package org.apache.spark.sql.util\n\nobject Utils {\n  def two(): Int = 2\n}\n",
        "c/T.scala": f"package org.apache.spark.deploy\n\nimport {imported}.Utils\n\n"
                     "object T {\n  def run(x: String): Unit = { Utils.localHostName(x) }\n}\n",
    }))
    calls = [e for e in result.edges if e.edge_type == "calls" and "localHostName" in e.dst]
    assert calls, "reach"
    assert [e.dst for e in calls] == ["scala:external:0-0:localHostName:unresolved"]


_KOTLIN_TWO_PACKAGES = {
    "a/One.kt": "package p.one\n\nfun assertThat(x: Any): Int = 1\n\n"
                "object Launcher {\n    fun start(cmd: String): Int = 0\n}\n",
    "b/Two.kt": "package p.two\n\nfun assertThat(x: Any): Int = 2\n\n"
                "object Launcher {\n    fun start(cmd: String): Int = 0\n}\n",
}


class TestKotlinBindsTheImportedPath:
    """kotlin records a qualified name for every symbol, so an import that the
    registry's same-named symbol contradicts can bind the project symbol AT the
    imported path. The registry keeps one symbol per name; the one it keeps is
    one of the two, so each test imports each in turn and one of the two runs
    contradicts it."""

    def _dsts(self, tmp_path: Path, name: str, pkg: str) -> list[str]:
        from _kotlin_linked import analyze_and_link

        result = analyze_and_link(_write(tmp_path, {**_KOTLIN_TWO_PACKAGES, "c/Use.kt": (
            f"package p.use\n\nimport p.{pkg}.assertThat\nimport p.{pkg}.Launcher\n\n"
            "class Use {\n    fun a(): Int = assertThat(1)\n"
            "    fun b(): Int = Launcher.start(\"x\")\n}\n")}))
        by_id = {s.id: s for s in result.symbols}
        return [by_id[e.dst].path for e in result.edges
                if e.edge_type == "calls" and e.dst in by_id and by_id[e.dst].name.endswith(name)]

    @pytest.mark.parametrize("pkg,folder", [("one", "a"), ("two", "b")])
    def test_a_bare_call_binds_the_imported_function(
            self, tmp_path: Path, pkg: str, folder: str) -> None:
        assert [Path(p).parent.name for p in self._dsts(tmp_path, "assertThat", pkg)] == [folder]

    @pytest.mark.parametrize("pkg,folder", [("one", "a"), ("two", "b")])
    def test_an_object_call_binds_the_imported_object(
            self, tmp_path: Path, pkg: str, folder: str) -> None:
        assert [Path(p).parent.name for p in self._dsts(tmp_path, "start", pkg)] == [folder]


def test_a_kotlin_companion_import_still_resolves(tmp_path: Path) -> None:
    """An import through a companion object
    (``okhttp3.Headers.Companion.headersOf``) names a member whose qualified
    name has no ``Companion`` segment; reading the import literally would
    withhold correct edges. The analyzer reports the call and the shared
    lookup binds it through the file's table, which drops the segment."""
    from _kotlin_linked import analyze_and_link

    result = analyze_and_link(_write(tmp_path, {
        "a/Headers.kt": "package okhttp3\n\nclass Headers {\n    companion object {\n"
                        "        fun headersOf(vararg s: String): Headers = Headers()\n    }\n}\n",
        "b/Use.kt": "package app\n\nimport okhttp3.Headers.Companion.headersOf\n\n"
                    "class Use {\n    fun go(): Any = headersOf(\"a\", \"b\")\n}\n",
    }))
    declared = {s.id: s.qualified_name for s in result.symbols}
    bound = [declared[e.dst] for e, resolved in _calls(result, "headersOf") if resolved]
    assert bound == ["okhttp3.Headers.headersOf"]


class TestImportedElsewhere:
    @pytest.mark.parametrize("qualified,imported,expected", [
        ("dev.acme.api.Issue", "dev.acme.api.Issue", False),
        ("dev.acme.api.Issue.Entity", "dev.acme.api.Issue", False),
        ("build.Process", "scala.sys.process.Process", True),
        ("build.ProcessX", "build.Process", True),
        ("build.Process", None, False),
        ("build.Process", "Process", False),
        (None, "scala.sys.process.Process", False),
        ("okhttp3.Headers.headersOf", "okhttp3.Headers.Companion.headersOf", False),
        ("okhttp3.TlsVersion.forJavaName", "okhttp3.CipherSuite.Companion.forJavaName", True),
    ])
    def test_cases(self, qualified: "str | None", imported: "str | None", expected: bool) -> None:
        assert imported_elsewhere(qualified, imported) is expected
