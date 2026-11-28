# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/robot.py
"""What the Robot Framework analyzer binds, on Robot's own rule (ADR-0064).

Robot looks a keyword up in the caller's own file, then in the namespace of
the suite that runs it (the suite file's keywords, then every resource file
it imports, directly or through others), comparing names with case, spaces
and underscores ignored; two keywords at one level are an error. The
analyzer has all of that in hand and binds itself: ``same_file`` or
``import``; a tie, or suites that run a resource file and disagree, leave
the call unresolved. It hands over no table: the shared linkers compare
names exactly, which is not Robot's comparison.

The first half pins each route; the second runs the whole pipeline with a
namesake of every callee in a directory that sorts first and, again, last.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_lang_common.robot import analyze_robot, normalized_keyword_name


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _analyze(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    return analyze_robot(_write(tmp_path, files))


def _calls(result: AnalysisResult, caller: str, path: str | None = None) -> list[Edge]:
    src = next(
        s.id for s in result.symbols
        if s.name == caller and (path is None or s.path == path)
    )
    return [e for e in result.edges if e.edge_type == "calls" and e.src == src]


def _target(result: AnalysisResult, edge: Edge) -> tuple[str, str]:
    assert edge.is_resolved, (edge.dst, edge.meta)
    sym = next(s for s in result.symbols if s.id == edge.dst)
    return sym.path, sym.name


def _at(edges: list[Edge], line: int) -> Edge:
    found = [e for e in edges if e.line == line]
    assert len(found) == 1, [(e.line, e.dst) for e in edges]
    return found[0]


def _suite(resources: list[str], steps: list[str], keywords: str = "") -> str:
    settings = "".join(f"Resource    {r}\n" for r in resources)
    body = "".join(f"    {s}\n" for s in steps)
    text = f"*** Settings ***\n{settings}\n*** Test Cases ***\nT1\n{body}"
    return text + (f"\n*** Keywords ***\n{keywords}" if keywords else "")


def _keywords(*names: str, body: str = "No Operation") -> str:
    return "*** Keywords ***\n" + "".join(f"{n}\n    {body}\n" for n in names)


# Line of the n-th step of ``_suite`` (0-based) when it has k resources.
def _step_line(k: int, n: int) -> int:
    return 1 + k + 1 + 1 + 1 + 1 + n


def test_names_compare_as_robot_compares_them() -> None:
    assert normalized_keyword_name("Push Image") == normalized_keyword_name("push_image")
    assert normalized_keyword_name("PushImage") == normalized_keyword_name("push image")


def test_the_callers_own_file_first_then_its_resources(tmp_path: Path) -> None:
    """``Own Kw`` is the suite's though a resource defines it too; ``Shared``
    is the resource's, written in another case; the deeper resource is in the
    namespace (imports are recursive)."""
    result = _analyze(tmp_path, {
        "suite.robot": _suite(["res/a.robot"], ["Own Kw", "shared", "Deep_Kw"], _keywords("Own Kw")),
        "res/a.robot": "*** Settings ***\nResource    b.robot\n\n" + _keywords("Own Kw", "Shared"),
        "res/b.robot": _keywords("Deep Kw"),
        "other.robot": _keywords("Own Kw", "Shared", "Deep Kw"),
    })
    calls = _calls(result, "T1")
    own, shared, deep = (_at(calls, _step_line(1, n)) for n in range(3))
    assert (own.meta["resolved_by"], _target(result, own)) == ("same_file", ("suite.robot", "Own Kw"))
    assert (shared.meta["resolved_by"], _target(result, shared)) == ("import", ("res/a.robot", "Shared"))
    assert _target(result, deep) == ("res/b.robot", "Deep Kw")


def test_imports_that_repeat_or_cycle_are_read_once(tmp_path: Path) -> None:
    """a imports b and c, c imports b again, b imports a: each file once."""
    result = _analyze(tmp_path, {
        "suite.robot": _suite(["a.robot"], ["In B"]),
        "a.robot": "*** Settings ***\nResource    b.robot\nResource    c.robot\n",
        "b.robot": "*** Settings ***\nResource    a.robot\n\n" + _keywords("In B"),
        "c.robot": "*** Settings ***\nResource    b.robot\n",
    })
    assert _target(result, _calls(result, "T1")[0]) == ("b.robot", "In B")


def test_two_keywords_at_one_level_are_unresolved(tmp_path: Path) -> None:
    """Two resources, or one file, defining the name: Robot's "Multiple
    keywords with name" error; a stub here."""
    result = _analyze(tmp_path, {
        "suite.robot": _suite(["x1.robot", "x2.robot"], ["Dup", "Twice"], _keywords("Twice", "Twice")),
        "x1.robot": _keywords("Dup"),
        "x2.robot": _keywords("Dup"),
    })
    calls = _calls(result, "T1")
    for n in range(2):
        stub = _at(calls, _step_line(2, n))
        assert not stub.is_resolved and "resolved_by" not in (stub.meta or {})


def test_a_resource_keyword_runs_in_the_namespace_of_its_suites(tmp_path: Path) -> None:
    """``Page Kw`` (pages.robot, which imports nothing) calls ``Helper``,
    which util.robot defines: every suite that runs pages.robot imports
    util.robot through common.robot. A suite that imports pages.robot alone
    holds no ``Helper``: it does not stop the bind."""
    result = _analyze(tmp_path, {
        "s1.robot": _suite(["common.robot"], ["Page Kw"]),
        "s2.robot": _suite(["pages.robot"], ["Page Kw"]),
        "common.robot": "*** Settings ***\nResource    pages.robot\nResource    util.robot\n",
        "pages.robot": _keywords("Page Kw", body="Helper"),
        "util.robot": _keywords("Helper"),
        "zzz.robot": _keywords("Helper"),
    })
    edge = _calls(result, "Page Kw")[0]
    assert (edge.meta["resolved_by"], _target(result, edge)) == ("import", ("util.robot", "Helper"))


def test_suites_that_disagree_leave_the_call_unresolved(tmp_path: Path) -> None:
    """pages.robot runs in s1 (whose ``Helper`` is a.robot's) and in s2
    (whose own keyword ``Helper`` wins): two keywords, not one."""
    result = _analyze(tmp_path, {
        "s1.robot": _suite(["pages.robot", "a.robot"], ["Page Kw"]),
        "s2.robot": _suite(["pages.robot"], ["Page Kw"], _keywords("Helper")),
        "pages.robot": _keywords("Page Kw", body="Helper"),
        "a.robot": _keywords("Helper"),
    })
    edge = _calls(result, "Page Kw")[0]
    assert not edge.is_resolved


def test_a_resource_no_suite_imports_is_read_in_its_own_closure(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "lib.robot": "*** Settings ***\nResource    util.robot\n\n" + _keywords("Top", body="Helper"),
        "util.robot": _keywords("Helper"),
        "other.robot": _keywords("Helper", "Unrelated"),
    })
    edge = _calls(result, "Top")[0]
    assert _target(result, edge) == ("util.robot", "Helper")


def test_a_keyword_not_in_the_namespace_is_a_stub(tmp_path: Path) -> None:
    """A namesake in a file the suite does not import is not reached; a test
    case is not a keyword (nothing calls it by name)."""
    result = _analyze(tmp_path, {
        "suite.robot": _suite([], ["Elsewhere", "T2"]) + "T2\n    No Operation\n",
        "other.robot": _keywords("Elsewhere"),
    })
    calls = _calls(result, "T1")
    for n in range(2):
        stub = _at(calls, _step_line(0, n))
        assert not stub.is_resolved
        assert stub.dst.endswith(":unresolved") and stub.dst.startswith("robot:external:0-0:")
    assert {e.meta["callee_name"] for e in calls} == {"Elsewhere", "T2"}


def test_a_behaviour_driven_prefix_is_dropped_when_the_whole_name_misses(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "suite.robot": _suite([], ["Given A User", "When Logged In", "Then Nothing"],
                              _keywords("A User", "When Logged In", "Logged In")),
    })
    calls = _calls(result, "T1")
    assert _target(result, _at(calls, _step_line(0, 0))) == ("suite.robot", "A User")
    assert _target(result, _at(calls, _step_line(0, 1))) == ("suite.robot", "When Logged In")
    assert not _at(calls, _step_line(0, 2)).is_resolved


def test_a_library_keyword_makes_no_edge_unless_a_user_keyword_has_the_name(tmp_path: Path) -> None:
    """BuiltIn's ``Sleep`` written ``sleep``, and ``Then Log`` with its BDD
    prefix: the library's, no edge. A user keyword ``Should Be Equal`` in
    the namespace wins over the library's (Robot's order)."""
    result = _analyze(tmp_path, {
        "suite.robot": _suite(["mine.robot"], ["sleep    1s", "Then Log    x", "Should Be Equal    a    b"]),
        "mine.robot": _keywords("Should Be Equal"),
    })
    calls = _calls(result, "T1")
    assert [e.line for e in calls] == [_step_line(1, 2)]
    assert _target(result, calls[0]) == ("mine.robot", "Should Be Equal")


def test_resource_files_with_the_resource_ending_are_read(tmp_path: Path) -> None:
    """``*.resource`` is a resource file: discovered, its keywords in the
    namespace, its ``Resource`` import a tree file."""
    result = _analyze(tmp_path, {
        "suite.robot": _suite(["keywords.resource"], ["From Resource"]),
        "keywords.resource": _keywords("From Resource"),
    })
    edge = _calls(result, "T1")[0]
    assert _target(result, edge) == ("keywords.resource", "From Resource")
    imports = [e for e in result.edges if e.edge_type == "imports"]
    assert [(e.dst, e.is_resolved) for e in imports] == [("robot:keywords.resource:1-1:file:file", True)]


def test_no_table_is_handed_over(tmp_path: Path) -> None:
    """The shared linkers compare names exactly; Robot does not."""
    result = _analyze(tmp_path, {"suite.robot": _suite([], ["X"])})
    assert result.import_scopes == {}


# ------------------------------------------------ through the whole pipeline

_PROGRAM = {
    "suites/a_suite.robot": _suite(
        ["../res/common.robot"],
        ["Own Kw", "Shared Kw", "push image", "Sleep    1s", "Dup Kw", "Page Kw"],
        _keywords("Own Kw"),
    ),
    "res/common.robot": (
        "*** Settings ***\nResource    pages.robot\nResource    util.robot\n"
        "Resource    x1.robot\nResource    x2.robot\n\n" + _keywords("Shared Kw", "Push Image")
    ),
    "res/pages.robot": _keywords("Page Kw", body="Helper Kw"),
    "res/util.robot": _keywords("Helper Kw"),
    "res/x1.robot": _keywords("Dup Kw"),
    "res/x2.robot": _keywords("Dup Kw"),
}
_NAMESAKES = _keywords("Own Kw", "Shared Kw", "Push Image", "push image", "Sleep", "Helper Kw", "Dup Kw")


def _pipeline(tmp_path: Path, namesakes_dir: str) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", {**_PROGRAM, f"{namesakes_dir}/other.robot": _NAMESAKES})
    out = tmp_path / "out.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _reached(data: dict[str, Any], caller_path: str, caller: str, line: int) -> set[tuple[str, str | None]]:
    nodes = {n["id"]: n for n in data["nodes"]}
    out: set[tuple[str, str | None]] = set()
    for e in data["edges"]:
        meta = e.get("meta") or {}
        src = nodes.get(e["src"]) or {}
        if e["type"] != "calls" or meta.get("superseded_by") or src.get("path") != caller_path:
            continue
        if src.get("name") != caller or line not in (meta.get("call_lines") or [e["line"]]):
            continue
        dst = nodes.get(e["dst"]) or {}
        out.add((f"{dst['path']}:{dst['name']}" if e.get("is_resolved") else "unresolved",
                 meta.get("resolved_by")))
    return out


@pytest.mark.parametrize("namesakes_dir", ["aaa", "zzz"])
def test_each_call_reaches_its_own_keyword_or_nothing(tmp_path: Path, namesakes_dir: str) -> None:
    data = _pipeline(tmp_path, namesakes_dir)
    suite = "suites/a_suite.robot"
    line = lambda n: _step_line(1, n)  # noqa: E731
    assert _reached(data, suite, "T1", line(0)) == {("suites/a_suite.robot:Own Kw", "same_file")}
    # through an import (Resource), and a name written in another case
    assert _reached(data, suite, "T1", line(1)) == {("res/common.robot:Shared Kw", "import")}
    assert _reached(data, suite, "T1", line(2)) == {("res/common.robot:Push Image", "import")}
    # a library keyword the tree also declares (outside the namespace): no edge
    assert _reached(data, suite, "T1", line(3)) == set()
    # two keywords at one level
    assert _reached(data, suite, "T1", line(4)) == {("unresolved", None)}
    # a resource keyword, in the namespace of the suite that runs it
    assert _reached(data, "res/pages.robot", "Page Kw", 3) == {("res/util.robot:Helper Kw", "import")}
