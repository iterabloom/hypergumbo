# SPDX-License-Identifier: AGPL-3.0-or-later
"""WI-narij: a scala process launch reaches its catalogue row.

``Process(cmd).!`` is the most common way to launch a process in scala. It is
companion-apply sugar for ``scala.sys.process.Process.apply(cmd)``, and the
scala analyzer emits it under the name ``Process``. The catalogue rowed only
``apply``, so this spelling was never classified. On sbt, 6 of 6 explicit-import
launches classified as nothing. A ``{boundary: subprocess, must_not_exist: true}``
claim therefore found no chain on a program that launches processes.

Every assertion goes through the production path: ``analyze_scala`` on a real
source file, then ``classify_call`` with the edge's ``dst_ref``, as verify-claims
calls it. REACH comes first: a fixture that emitted no edge would pass every
negative control vacuously.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.io_boundary import classify_call, load_catalog
from hypergumbo_lang_mainstream.scala import analyze_scala

_MODULE = "scala.sys.process.Process"


def _classified(tmp_path: Path, source: str) -> dict[str, "str | None"]:
    """``{callee name: "module.name" or None}`` for every unresolved call edge."""
    (tmp_path / "A.scala").write_text(source)
    catalog = {"scala": load_catalog("scala")}
    out: dict[str, "str | None"] = {}
    for edge in analyze_scala(tmp_path).edges:
        if edge.edge_type != "calls" or edge.is_resolved:
            continue
        prim = classify_call(catalog, edge.dst, edge.meta, dst_ref=edge.dst_ref)
        out[edge.dst.split(":")[-2]] = None if prim is None else f"{prim.module}.{prim.name}"
    return out


def _mapped(root: Path, source: str) -> dict:
    """The whole run's map of one file (the linkers and finalize included)."""
    import json

    from hypergumbo_core.cli import run_behavior_map

    root.mkdir(parents=True)
    (root / "A.scala").write_text(source)
    out = root / "map.json"
    run_behavior_map(repo_root=root, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


@pytest.mark.parametrize("imports", [
    "import scala.sys.process.Process",
    "import scala.sys.process._",
    "import scala.sys.process.*",
], ids=["explicit", "wildcard-2", "wildcard-3"])
def test_the_companion_sugar_is_a_launch(tmp_path: Path, imports: str) -> None:
    got = _classified(tmp_path, f"""{imports}

object A {{
  def run(c: String): Int = Process(c).!
  def control(p: String): Unit = {{ val f = new java.io.File(p); f.delete() }}
}}
""")
    assert got.get("delete") == "java.io.File.delete", got  # reach
    assert got.get("Process") == f"{_MODULE}.Process", got


def test_the_launch_crosses_both_boundaries() -> None:
    """The fs_write and subprocess rows are ``simultaneous``. A launch that
    tagged only fs_write was INV-zumin's defect: the subprocess claim found no
    chain."""
    assert load_catalog("scala").simultaneous_boundaries_for(f"{_MODULE}.Process") == {
        "fs_write", "subprocess"}


def test_the_explicit_apply_still_classifies(tmp_path: Path) -> None:
    got = _classified(tmp_path, """import scala.sys.process.Process

object A { def run(c: String): Unit = { Process.apply(c).run() } }
""")
    assert got.get("apply") == f"{_MODULE}.apply", got


def test_a_project_process_is_not_a_launch(tmp_path: Path) -> None:
    """A project type named Process is no launch: the shared linker binds
    ``Process(c)`` to it in-repo (ADR-0064) and the run marks the analyzer's
    stub superseded, which the catalogue's short-name gate does not classify
    (``io_boundary``, WI-vidof). An unrelated bare ``apply`` does not match
    the companion row: it needs module context."""
    got = _classified(tmp_path, """case class Process(name: String)

object A {
  def make(c: String): Process = Process(c)
  def look(m: Map[String, Int]): Int = m.apply("x")
  def bare(): Unit = apply()
  def control(p: String): Unit = { val f = new java.io.File(p); f.delete() }
}
""")
    assert got.get("delete") == "java.io.File.delete", got  # reach
    assert "apply" in got, got  # reach: the bare apply was emitted
    assert got["apply"] is None, got
    data = _mapped(tmp_path / "run", "case class Process(name: String)\n\n"
                   "object A {\n  def make(c: String): Process = Process(c)\n}\n")
    nodes = {n["id"]: n for n in data["nodes"]}
    calls = [e for e in data["edges"] if e["type"] == "calls" and (
        (nodes.get(e["dst"]) or {}).get("name") == "Process"
        or e["dst"].endswith(":Process:unresolved"))]
    bound = [e for e in calls if e.get("is_resolved")]
    assert [nodes[e["dst"]]["kind"] for e in bound] == ["class"], calls
    assert all((e.get("meta") or {}).get("superseded_by")
               for e in calls if not e.get("is_resolved")), calls
