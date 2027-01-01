# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forecast of a smart-test run: its tests, new ones included, and the steps around them."""
# covers: scripts/lib/run_forecast.py
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "lib"))
import run_forecast as forecast  # noqa: E402 -- after the path


@pytest.fixture
def timings(tmp_path: Path) -> Path:
    return tmp_path / "notebook" / "test_timings.json"


def _store(timings: Path, tests: dict[str, Any]) -> None:
    timings.parent.mkdir(exist_ok=True)
    timings.write_text(json.dumps(
        {name: {"runs": [{"seconds": s} for s in (runs if isinstance(runs, list) else [runs])]}
         for name, runs in tests.items()}))


def _write(root: Path, **files: str) -> None:
    for name, text in files.items():
        (root / f"{name}.py").write_text(text)


def test_a_file_takes_the_sum_of_its_tests_each_the_mean_of_its_runs(tmp_path: Path, timings: Path) -> None:
    _store(timings, {"test_a.py::test_x": [1.0, 3.0], "test_a.py::TestY::test_y[a::b]": 4.0,
                     "test_b.py::test_z": 50.0})
    _write(tmp_path, test_a="def test_x(): pass\nclass TestY:\n    def test_y(self, p): pass\n")
    assert forecast.file_seconds(["test_a.py"], tmp_path, timings) == {"test_a.py": 6.0}


def test_a_new_test_counts_as_an_average_one(tmp_path: Path, timings: Path) -> None:
    _store(timings, {"test_a.py::test_x": 1.0, "test_b.py::test_z": 3.0})       # 2 s on average
    _write(tmp_path,
           test_a="def test_x(): pass\ndef test_added(): pass\n",
           test_new="def test_1(): pass\nasync def test_2(): pass\n\n"
                    "class TestC:\n    def test_3(self): pass\n"
                    "TEXT = '''\ndef test_in_a_string(): pass\n'''\n"
                    "def helper():\n    def test_nested(): pass\n",
           test_broken="def test_1(): pass\ndef test_2(:\n")
    got = forecast.file_seconds(["test_a.py", "test_new.py", "test_broken.py", "gone.py"],
                                tmp_path, timings)
    assert got == {"test_a.py": 3.0, "test_new.py": 6.0, "test_broken.py": 4.0}


def test_nothing_stored_means_nothing_known(tmp_path: Path, timings: Path) -> None:
    _write(tmp_path, test_a="def test_x(): pass\n")
    assert forecast.file_seconds(["test_a.py"], tmp_path, timings) == {}
    _store(timings, {"test_a.py::test_x": []})
    assert forecast.file_seconds(["test_a.py"], tmp_path, timings) == {}
    timings.write_text("[]")
    assert forecast.file_seconds(["test_a.py"], tmp_path, timings) == {}


def test_a_step_costs_what_it_cost_the_runs_nearest_in_size(timings: Path) -> None:
    for files, seconds in ((1, 2.0), (2, 3.0), (3, 4.0), (2300, 90.0), (2310, 95.0), (2320, 99.0)):
        forecast.record({"collection": seconds}, files, timings)
    costs = json.loads(forecast.costs_path(timings).read_text())
    assert forecast.cost("collection", 1, costs) == 3.0
    assert forecast.cost("collection", 2000, costs) == 95.0
    assert forecast.cost("wrap-up", 1, costs) == 0.0, "never stored"
    assert forecast.cost("x", 1, {"x": [{"files": 1}, {"files": "?", "seconds": 1}]}) == 0.0


def test_only_the_steps_still_ahead_are_in_a_forecast(timings: Path) -> None:
    forecast.record(dict.fromkeys(forecast.BEFORE + forecast.REMOTE, 100.0), 1, timings)
    forecast.record(dict.fromkeys(forecast.AHEAD, 2.0), 1, timings)
    assert forecast.around(1, timings) == 6.0


def test_the_store_keeps_the_latest_runs_and_leaves_no_other_file(timings: Path) -> None:
    for seconds in range(forecast.KEPT + 5):
        forecast.record({"claims": float(seconds)}, 1, timings)
    runs = json.loads(forecast.costs_path(timings).read_text())["claims"]
    assert [run["seconds"] for run in runs] == list(range(5, forecast.KEPT + 5))
    assert [path.name for path in timings.parent.iterdir()] == ["smart_test_costs.json"]


def _main(monkeypatch: pytest.MonkeyPatch, timings: Path, targets: str, *args: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(targets))
    assert forecast.main(["--timings", str(timings), *args]) == 0


_WHOLE = {"workers_s": 2.0, "collected_s": 7.0, "last_report_s": 20.0, "stopped": None}


@pytest.mark.parametrize(("outcome", "ahead"), [
    (_WHOLE, {"worker start-up": 2.0, "collection": 5.0, "wrap-up": 3.0}),
    ({**_WHOLE, "workers_s": None}, {"worker start-up": 0.0, "collection": 7.0, "wrap-up": 3.0}),
    ({**_WHOLE, "stopped": "maxfail"}, {}),
    ({**_WHOLE, "last_report_s": None}, {}),
    (None, {}),
])
def test_a_run_stores_each_step_under_its_name(
        tmp_path: Path, timings: Path, monkeypatch: pytest.MonkeyPatch,
        outcome: Any, ahead: dict[str, float]) -> None:
    (tmp_path / "outcome.json").write_text(json.dumps(outcome))
    _main(monkeypatch, timings, "tests/test_a.py\ntests/test_b.py::test_x\n-p\npytest_x\n--tb=short\n",
          "record", "--gate", "1", "--selection", "10", "--total", "40", "--tests", "23",
          "--outcome", str(tmp_path / "outcome.json"))
    stored = json.loads(forecast.costs_path(timings).read_text())
    assert {step: run["seconds"] for step, (run,) in stored.items()} \
        == {"type gate": 1.0, "selection": 10.0, "other steps": 6.0, **ahead}
    assert {run["files"] for (run,) in stored.values()} == {2}


def test_a_run_given_directories_is_not_stored(timings: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _main(monkeypatch, timings, "tests packages/core/tests", "record", "--gate", "1",
          "--selection", "1", "--total", "4", "--tests", "2")
    assert not timings.parent.exists()


def test_the_printed_estimate_is_of_the_whole_run(tmp_path: Path, timings: Path,
                                                  monkeypatch: pytest.MonkeyPatch,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    cpus = os.cpu_count() or 1
    say = ("estimate", "--repo-root", str(tmp_path), "--elapsed", "20")
    _main(monkeypatch, timings, "test_a.py", *say)
    assert capsys.readouterr().out == "", "nothing is known: nothing is said"
    _store(timings, {"test_a.py::test_x": 30.0 * cpus})
    forecast.record(dict.fromkeys(forecast.AHEAD, 4.0), 1, timings)
    _main(monkeypatch, timings, "test_a.py", *say)
    assert capsys.readouterr().out \
        == f"~1m @ {cpus} CPUs: 20s so far, 30s of tests, 12s around them\n"


_FUNCTION = "changed_files_since"


def test_the_manifest_is_not_one_of_the_changes(tmp_path: Path) -> None:
    """Committed, edited or both: the selection is for the change, and the same
    before and after the manifest it produced was committed."""
    lines = (REPO_ROOT / "scripts" / "smart-test").read_text(encoding="utf-8").splitlines()
    start = lines.index(f"{_FUNCTION}() {{")
    function = "\n".join(lines[start:lines.index("}", start) + 1])

    def sh(script: str) -> list[str]:
        done = subprocess.run(["bash", "-c", f"set -euo pipefail\n{script}"], cwd=tmp_path,
                              capture_output=True, text=True, check=True)
        return done.stdout.split()

    sh("git init -q . && git config user.name t && git config user.email t@example.invalid"
       " && mkdir .ci && echo a > .ci/affected-tests.txt && echo a > .ci/other.txt"
       " && git add -A && git commit -qm base")
    ask = f"{function}\n{_FUNCTION} HEAD~1"
    sh("echo b > .ci/other.txt && git commit -qam change")
    before = sh(ask)
    sh("echo b > .ci/affected-tests.txt && git commit -q --amend -a --no-edit"
       " && echo c > .ci/affected-tests.txt")
    assert before == [".ci/other.txt"] == sh(ask)
    sh("git checkout -q . && git reset -q --hard HEAD~1 && echo d > .ci/affected-tests.txt"
       " && git commit -qam manifest")
    assert sh(ask) == [], "the manifest alone is no change"
