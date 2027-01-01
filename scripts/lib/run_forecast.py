# SPDX-License-Identifier: AGPL-3.0-or-later
"""How long a smart-test run will take here: its tests, and what goes on around them.

Two readers share this file, so that they cannot disagree about one selection:
``scripts/smart-test`` (the printed estimate) and ``smart_test_remote.py``
(whether a run is offered to the runners, and how its files are split).

THE TESTS. ``scripts/test-leaderboard`` stores the last durations of every test.
A test counts for the mean of its stored runs, a file for the sum of its tests.
A test function the store does not know counts for the mean of all stored tests
(:func:`file_seconds`). The forecast is made before collection, so such functions
are found in the file's text: a parametrized one counts once, and one made at run
time is not seen. A selection's tests take their sum divided by the processors.

AROUND THE TESTS. Starting the workers, collecting, and ending the run (coverage
is combined then) take about the same time whether the tests take a second or a
minute. Each run stores what each step cost it, under the step's name and with the
number of test files it ran, in ``smart_test_costs.json`` beside the durations
(:func:`record`). Collection grows with the number of files, so a forecast takes
the median of the stored runs NEAREST IN SIZE, not of the latest ones
(:func:`cost`). Before any run has stored a step, it counts for nothing.

WHICH STEPS A FORECAST COUNTS. ``AHEAD``: those still to come when it is made.
The type gate and the selection are over by then. The printed estimate adds the
seconds they really took; the runners' decision leaves them out, since they are
spent whichever way it goes. They are stored all the same, as are the steps of a
run on the runners (``REMOTE``), so that the two ways can be compared.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import statistics
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

TIMINGS = Path.home() / "hypergumbo_lab_notebook" / "test_timings.json"

#: The steps of a run here that follow the forecast.
AHEAD = ("worker start-up", "collection", "wrap-up")
#: The steps of a run that precede it.
BEFORE = ("type gate", "selection", "other steps")
#: The steps of a run on the runners, beside the tests themselves.
REMOTE = ("packing", "claims", "results")

#: Runs stored per step, and how many of them a forecast reads.
KEPT, READ = 30, 3

_TEST_FUNCTION = re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+(test\w*)[ \t]*\(", re.M)


def costs_path(timings: Path) -> Path:
    """Where the steps' costs are kept: beside the durations."""
    return timings.with_name("smart_test_costs.json")


def _read(path: Path) -> dict[str, Any]:
    try:
        stored = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def _mean_run(record: Any) -> Optional[float]:
    try:
        return statistics.fmean(float(run["seconds"]) for run in record["runs"])
    except (KeyError, TypeError, ValueError):       # no runs is a StatisticsError, a ValueError
        return None


def _function(rest: str) -> str:
    """``TestX::test_y[a::b]`` names the function ``test_y``."""
    return rest.split("[", 1)[0].rsplit("::", 1)[-1]


def test_functions(text: str, known: Iterable[str] = ()) -> list[str]:
    """The test functions ``text`` defines, one entry per definition. The cheap scan
    also matches a definition inside a string, so a text that seems to hold a
    function ``known`` does not name is parsed."""
    found = _TEST_FUNCTION.findall(text)
    if set(found) <= set(known):
        return found
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return found
    bodies: list[Any] = [tree, *(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef))]
    return [node.name for body in bodies for node in body.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test")]


def file_seconds(files: Iterable[str], root: Path, timings: Path) -> dict[str, float]:
    """``{file: seconds}`` for the files anything is known or presumed about."""
    wanted = set(files)
    found: dict[str, float] = {}
    known: dict[str, set[str]] = {}
    every: list[float] = []
    for test, record in _read(timings).items():
        seconds = _mean_run(record)
        if seconds is None:
            continue
        every.append(seconds)
        path, _, rest = test.partition("::")
        if path in wanted:
            found[path] = found.get(path, 0.0) + seconds
            known.setdefault(path, set()).add(_function(rest))
    if not every:
        return found
    presumed = statistics.fmean(every)
    for path in wanted:
        try:
            text = (root / path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        names = known.get(path, set())
        new = sum(name not in names for name in test_functions(text, names))
        if new:
            found[path] = found.get(path, 0.0) + new * presumed
    return found


def cost(step: str, files: int, costs: Mapping[str, Any]) -> float:
    """What ``step`` costs a run of ``files`` test files (module docstring)."""
    runs = []
    for run in costs.get(step) or []:
        try:
            runs.append((abs(int(run["files"]) - files), float(run["seconds"])))
        except (KeyError, TypeError, ValueError):
            continue
    nearest = sorted(runs, key=lambda run: run[0])[:READ]
    return statistics.median(seconds for _, seconds in nearest) if nearest else 0.0


def around(files: int, timings: Path, steps: Iterable[str] = AHEAD) -> float:
    """What the steps around the tests of a run here will cost."""
    costs = _read(costs_path(timings))
    return sum(cost(step, files, costs) for step in steps)


def record(seconds: Mapping[str, float], files: int, timings: Path) -> None:
    """Store what each step cost a run of ``files`` test files. Two runs ending
    together can lose one's figures, never leave half a file."""
    path = costs_path(timings)
    costs = _read(path)
    now = datetime.now(timezone.utc).isoformat()
    for step, took in seconds.items():
        runs = costs.get(step)
        costs[step] = [*(runs if isinstance(runs, list) else []),
                       {"timestamp": now, "files": files, "seconds": round(max(0.0, took), 1)}
                       ][-KEPT:]
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=path.name)
    with os.fdopen(handle, "w") as out:
        json.dump(costs, out, indent=1, sort_keys=True)
    os.replace(name, path)


def steps_of_a_local_run(outcome: Mapping[str, Any], tests_s: float) -> dict[str, float]:
    """The ``AHEAD`` steps of a run that took ``tests_s`` from pytest's start to its
    end, from the file ``pytest_run_outcome`` wrote; ``{}`` for a run that was
    stopped or ran nothing, which says nothing about a whole one."""
    collected, last = outcome.get("collected_s"), outcome.get("last_report_s")
    if outcome.get("stopped") or collected is None or last is None:
        return {}
    workers = outcome.get("workers_s") or 0.0
    return dict(zip(AHEAD, (workers, collected - workers, tests_s - last), strict=True))


def _spoken(seconds: float) -> str:
    return f"{seconds / 60:.0f}m" if seconds >= 60 else f"{seconds:.0f}s"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="run_forecast")
    parser.add_argument("--timings", type=Path, default=TIMINGS)
    commands = parser.add_subparsers(dest="command", required=True)
    say = commands.add_parser("estimate", help="print a run's forecast; test files on stdin")
    say.add_argument("--repo-root", type=Path, required=True)
    say.add_argument("--elapsed", type=float, default=0.0, help="seconds this run has taken already")
    keep = commands.add_parser("record", help="store what a run's steps cost; its targets on stdin")
    for name in ("gate", "selection", "total", "tests"):
        keep.add_argument(f"--{name}", type=float, required=True)
    keep.add_argument("--outcome", type=Path, help="pytest_run_outcome's file (a run here)")
    args = parser.parse_args(argv)
    files = sorted({name.split("::", 1)[0] for name in sys.stdin.read().split()})
    if args.command == "record":
        # Pytest's other arguments come with the files. A run given directories
        # has no number of files to be stored under, and is not stored.
        files = [name for name in files if re.search(r"(^|/)test_[^/]*\.py$", name)]
        if not files:
            return 0
        seconds = dict(zip(BEFORE, (args.gate, args.selection,
                                    args.total - args.gate - args.selection - args.tests),
                           strict=True))
        if args.outcome:
            seconds.update(steps_of_a_local_run(_read(args.outcome), args.tests))
        record(seconds, len(files), args.timings)
        return 0
    cpus = os.cpu_count() or 1
    tests = sum(file_seconds(files, args.repo_root, args.timings).values()) / cpus
    if not tests:
        return 0
    extra = around(len(files), args.timings)
    print(f"~{_spoken(args.elapsed + extra + tests)} @ {cpus} CPUs: {_spoken(args.elapsed)} so far, "
          f"{_spoken(tests)} of tests, {_spoken(extra)} around them")
    return 0


if __name__ == "__main__":
    sys.exit(main())
