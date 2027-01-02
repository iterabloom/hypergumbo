# SPDX-License-Identifier: AGPL-3.0-or-later
"""``test-coverage --coverage-report``: what ran, beside what tests reach in the graph.

The reports are real: :func:`sample` runs pytest with coverage.py on a small
project and has it write both formats. In that project ``run`` calls
``do_start`` through ``globals()``, which no graph sees, and ``maybe`` calls
``rarely`` only on a branch the test does not take. So one test run must give
one function that ran without a way to it, and one with a way that did not run.
What coverage.py does not write (test names in LCOV, LCOV's newer records,
another machine's paths) is given as text.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.coverage_report import (
    CoverageReportError,
    Observed,
    TestNames,
    compare,
    observe,
    read_coverage_report,
    same_test,
)
from hypergumbo_core.schema import OBSERVED_EXECUTION_SCHEMA_VERSION

_SOURCE = '''\
def run(name):
    return globals()["do_" + name]()


def do_start():
    return 1


def rarely():
    return 2


def maybe(wanted):
    if wanted:
        return rarely()
    return 0


def unused():
    return 3


def short(x): return x


class Motor:
    def go(
        self,
        speed=1,
    ):
        """Runs."""
        return speed
'''
_TESTS = '''\
import pytest
from pkg import m


def test_start():
    assert m.run("start") == 1


class TestMaybe:
    @pytest.mark.parametrize("wanted", [0, ""])
    def test_no(self, wanted):
        assert m.maybe(wanted) == 0


def test_motor():
    assert m.Motor().go() == m.short(1)
'''


@pytest.fixture(scope="module")
def sample(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The project, its survey (``map.json``) and the reports of one test run."""
    root = tmp_path_factory.mktemp("sample")
    (root / "pkg").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "m.py").write_text(_SOURCE)
    (root / "tests").mkdir()
    (root / "tests" / "test_m.py").write_text(_TESTS)
    env = {name: value for name, value in os.environ.items()
           if not name.startswith(("COV_", "COVERAGE_", "PYTEST_"))}
    env["PYTHONPATH"] = str(root)

    def python(*args: str) -> None:
        subprocess.run([sys.executable, "-m", *args], cwd=root, env=env, check=True,
                       capture_output=True, timeout=120)

    python("pytest", "-q", "-p", "no:cacheprovider", "--rootdir=.", "--cov=pkg",
           "--cov-context=test", "--cov-report=", "tests")
    python("coverage", "json", "--show-contexts", "-o", "named.json")
    python("coverage", "json", "-o", "plain.json")
    python("coverage", "lcov", "-o", "plain.lcov")
    # No --backend: the command writes it into this process's environment, and
    # what a shared fixture leaves there stays for every later test of the worker.
    assert main(["survey", "--no-sketch-fan-out", "--no-handler-slices",
                 "--out", str(root / "map.json"), str(root)]) == 0
    return root


def _ask(sample: Path, report: str, *more: str) -> dict[str, Any]:
    out = sample / "answer.json"
    with out.open("w") as handle:
        before, sys.stdout = sys.stdout, handle
        try:
            code = main(["test-coverage", str(sample), "--input", str(sample / "map.json"),
                         "--coverage-report", str(sample / report), "--format", "json", *more])
        finally:
            sys.stdout = before
    assert code == 0
    answer = json.loads(out.read_text())
    assert (answer["view"], answer["schema_version"]) == (
        "observed-execution", OBSERVED_EXECUTION_SCHEMA_VERSION)
    return answer


def _names(entries: list[dict[str, Any]]) -> list[str]:
    return sorted(one["name"] for one in entries)


def test_a_link_the_graph_lacks_and_a_branch_not_taken(sample: Path) -> None:
    got = _ask(sample, "named.json")
    assert _names(got["ran_only"]) == ["do_start"]
    assert got["ran_only"][0]["ran_by"] == ["tests/test_m.py::test_start"]
    assert got["ran_only"][0]["reached_by"] == []
    assert _names(got["reached_only"]) == ["rarely"]
    assert got["summary"] == {"both": 4, "ran_only": 1, "reached_only": 1, "neither": 1,
                              "undecided": 0, "not_in_report": 0}
    assert got["pairs"] == {"ran": 5, "held_by_graph": 4}
    assert got["report"]["names_tests"] is True
    assert got["report"]["tests_not_in_survey"] == got["report"]["functions_not_in_survey"] == 0


@pytest.mark.parametrize("asked, ran_only, reached_only, both", [
    ("test_start", ["do_start"], [], 1),
    ("tests/test_m.py::TestMaybe::test_no", [], ["rarely"], 1),
    ("TestMaybe::test_no[0]", [], ["rarely"], 1),
    ("test_motor", [], [], 2),
])
def test_one_named_test(sample: Path, asked: str, ran_only: list[str], reached_only: list[str],
                        both: int) -> None:
    got = _ask(sample, "named.json", "--test", asked)
    assert (_names(got["ran_only"]), _names(got["reached_only"])) == (ran_only, reached_only)
    assert got["summary"]["both"] == both and got["test"] == asked


@pytest.mark.parametrize("report", ["plain.json", "plain.lcov"])
def test_without_test_names_both_formats_say_the_same(sample: Path, report: str) -> None:
    got = _ask(sample, report)
    assert (_names(got["ran_only"]), _names(got["reached_only"])) == (["do_start"], ["rarely"])
    assert got["report"]["names_tests"] is False and got["pairs"]["ran"] == 0


def test_a_function_on_its_def_line_is_told_from_its_import_by_a_test_s_name(sample: Path) -> None:
    assert _ask(sample, "named.json")["summary"]["undecided"] == 0
    assert _ask(sample, "plain.json")["summary"]["undecided"] == 1, "def short(x): return x"


def test_the_text_lists_both_disagreements(sample: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def text(*more: str) -> str:
        capsys.readouterr()
        assert main(["test-coverage", str(sample), "--input", str(sample / "map.json"),
                     "--coverage-report", str(sample / "named.json"), *more]) == 0
        return capsys.readouterr().out

    said = text()
    assert "pkg/m.py:5  do_start()\n      ran in test_m.py::test_start\n" in said
    assert "pkg/m.py:9  rarely()\n" in said
    assert "Of 5 pairs of a test and a function it ran, the graph holds 4 (80%)." in said
    assert "not in the survey" not in said
    one = text("--test", "test_motor")
    assert "Test: test_motor\n" in one and "do_start" not in one


def test_more_than_the_limit_and_several_tests_are_counted(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    nodes = [_node(f"f{n}", n * 10) for n in range(1, 4)]
    (tmp_path / "map.json").write_text(json.dumps({"nodes": nodes, "edges": []}))
    rows = "".join(f"TN:{test}\nSF:/ci/build/a.py\nFN:{n}0,f{n}\nFNDA:1,f{n}\nend_of_record\n"
                   for n in range(1, 4) for test in ("one", "two"))
    (tmp_path / "r.lcov").write_text(rows + "SF:/ci/build/gone.py\nFN:1,g\nFNDA:1,g\n")
    assert main(["test-coverage", str(tmp_path), "--input", str(tmp_path / "map.json"),
                 "--coverage-report", str(tmp_path / "r.lcov"), "--top", "1"]) == 0
    said = capsys.readouterr().out
    assert "a.py:10  f1()\n      ran in one and 1 more\n  ... and 2 more (--top N shows N)\n" in said
    assert "1 functions of the report are not in the survey" in said
    assert "2 tests of the report are not in the survey" in said


@pytest.mark.parametrize("flags, said", [
    (["--test", "test_start"], "--test needs --coverage-report"),
    (["--coverage-report", "named.json", "--min-tests", "1"], "do not go with --coverage-report"),
    (["--coverage-report", "gone.json"], "cannot read"),
    (["--coverage-report", "map.json"], "does not list functions"),
    (["--coverage-report", "tests/test_m.py"], "neither coverage.py's JSON report"),
    (["--coverage-report", "plain.json", "--test", "test_start"], "--cov-context=test"),
    (["--coverage-report", "named.json", "--test", "test_gone"],
     "no test of the survey is named test_gone"),
])
def test_what_cannot_be_answered_says_why_and_exits_2(
        sample: Path, capsys: pytest.CaptureFixture[str], flags: list[str], said: str) -> None:
    flags = [str(sample / flag) if "." in flag else flag for flag in flags]
    capsys.readouterr()
    assert main(["test-coverage", str(sample), "--input", str(sample / "map.json"), *flags]) == 2
    told = capsys.readouterr()
    assert said in told.err and told.out == ""


# ── reading ─────────────────────────────────────────────────────────────────

def _read(tmp_path: Path, text: str) -> dict[str, tuple[int, Any, set[str]]]:
    (tmp_path / "r").write_text(text)
    return {one.name: (one.line, one.ran, set(one.tests))
            for one in read_coverage_report(tmp_path / "r").functions}


def test_lcov_counts_add_up_over_tests_and_only_tests_that_ran_it_are_named(tmp_path: Path) -> None:
    got = _read(tmp_path, "TN:a\nSF:x.cpp\nFN:3,void f(int, int)\nFN:9,12,g\nFNDA:2,void f(int, int)\n"
                          "FNDA:0,g\nFNDA:1,unknown\nend_of_record\n"
                          "TN:b\nSF:x.cpp\nFN:3,void f(int, int)\nFNDA:0,void f(int, int)\nend_of_record\n")
    assert got == {"void f(int, int)": (3, True, {"a"}), "g": (9, False, set())}


def test_lcov_s_newer_function_records(tmp_path: Path) -> None:
    assert _read(tmp_path, "TN:\nSF:x.cpp\nFNL:0,3,8\nFNA:0,2,f\nFNL:1,9\nFNA:1,0,g\n") == {
        "f": (3, True, set()), "g": (9, False, set())}


@pytest.mark.parametrize("text, said", [
    ("SF:x.c\nDA:1,1\nend_of_record\n", "counts lines and no functions"),
    ("SF:x.c\nFN:one,f\n", "a line it should not: FN:one,f"),
    ('{"files": ', "does not list functions"),
])
def test_a_report_without_functions_is_refused(tmp_path: Path, text: str, said: str) -> None:
    with pytest.raises(CoverageReportError, match=said):
        _read(tmp_path, text)


def test_a_coverage_py_function_with_nothing_to_run_is_undecided(tmp_path: Path) -> None:
    region = {"start_line": 4, "executed_lines": [], "missing_lines": []}
    assert _read(tmp_path, json.dumps({"files": {"a.py": {"functions": {"f": region, "": {}}}}})) == {
        "f": (4, None, set())}


# ── joining ─────────────────────────────────────────────────────────────────

def _node(name: str, start: int, end: int = 0, path: str = "a.py") -> dict[str, Any]:
    return {"id": f"{path}:{start}:{name}", "name": name, "path": path, "kind": "function",
            "span": {"start_line": start, "end_line": end or start + 5}}


def _observe(tmp_path: Path, nodes: list[dict[str, Any]], *records: str) -> Observed:
    (tmp_path / "r").write_text("".join(
        f"SF:{path}\nFN:{line},{name}\nFNDA:{runs},{name}\nend_of_record\n"
        for path, line, name, runs in (one.split("|") for one in records)))
    return observe(read_coverage_report(tmp_path / "r"), nodes)


def test_the_innermost_function_of_that_name_is_the_one(tmp_path: Path) -> None:
    nodes = [_node("A.go", 1, 30), _node("A.go.B.go", 10, 20), _node("other", 11, 12)]
    assert _observe(tmp_path, nodes, "a.py|11|B::go(int)|1").ran == {"a.py:10:A.go.B.go": True}


def test_a_name_that_says_nothing_needs_the_line_to_itself(tmp_path: Path) -> None:
    nodes = [_node("f", 1, 30), _node("g", 40), _node("h", 50), _node("i", 50)]
    seen = _observe(tmp_path, nodes, "a.py|1|(anonymous_0)|1", "a.py|7|(anonymous_1)|1",
                    "a.py|40|g|0", "a.py|40|(anonymous_2)|1", "a.py|50|_ZN1hEv|1")
    assert seen.ran == {"a.py:1:f": True, "a.py:40:g": False}
    assert seen.unmatched == 3, "inside f, beside g, and where two functions start"


def test_records_of_one_function_add_up(tmp_path: Path) -> None:
    seen = _observe(tmp_path, [_node("f", 1)], "a.py|1|f<int>|0", "a.py|1|f<char>|1")
    assert seen.ran == {"a.py:1:f": True}


def test_another_machine_s_paths_lose_the_part_that_makes_most_match(tmp_path: Path) -> None:
    nodes = [_node("f", 1, path="src/a.js"), _node("g", 1, path="src/b.js"), _node("h", 1, path="b.js")]
    seen = _observe(tmp_path, nodes, "/ci/w/src/a.js|1|f|1", "/ci/w/src/b.js|1|g|1", "/opt/lib/b.js|1|h|1")
    assert set(seen.ran) == {"src/a.js:1:f", "src/b.js:1:g"} and seen.unmatched == 1
    assert _observe(tmp_path, nodes, "C:\\w\\src\\a.js|1|f|1").ran == {"src/a.js:1:f": True}


def test_a_test_s_name_is_one_test_or_none() -> None:
    names = TestNames([{"id": "1", "path": "tests/test_a.py", "name": "TestC.test_m"},
                       {"id": "2", "path": "more/tests/test_b.py", "name": "test_m"},
                       {"id": "3", "path": "tests/test_b.py", "name": "test_m"}])
    assert names.the_one("tests/test_a.py::TestC::test_m[a.b/c]") == "1"
    assert names.the_one("pkg.tests.test_a.TestC.test_m") == "1"
    assert names.the_one("more/tests/test_b.py::test_m") is None, "two can be meant"
    assert names.the_one("test_gone") is None
    assert names.all_of("test_m") == ["1", "2", "3"]
    assert same_test("TestC::test_m", "tests/test_a.py::TestC::test_m[x]")
    assert not same_test("test_m", "tests/test_a.py::my_test_m")


def test_a_recorded_test_the_map_lacks_still_says_that_it_ran() -> None:
    observed = Observed(ran={"f": True}, tests={"f": {"gone", "here"}})
    got = compare({"f": {"t"}, "g": set()}, observed,
                  TestNames([{"id": "t", "path": "t.py", "name": "here"}]))
    assert (got.both, got.not_in_report, got.unknown_tests) == (["f"], ["g"], 1)
    assert (got.pairs_ran, got.pairs_held) == (1, 1)
