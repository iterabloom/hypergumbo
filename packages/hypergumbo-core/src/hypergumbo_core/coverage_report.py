# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a coverage report says ran, set beside what the static graph says tests reach.

``hypergumbo test-coverage --coverage-report FILE`` uses this. The two answer
different questions: the graph says which functions a test could get to, a
report says which ran in one run. They are kept apart. Nothing here changes
the map, makes an edge or runs a test.

What is read
------------
- **coverage.py's JSON report** (``coverage json``). It lists each function's
  own body lines, and with ``--show-contexts`` which test ran each of them.
- **LCOV**, which the coverage tools of JavaScript, C and C++, Rust and Dart
  write too. It counts runs per function (``FN``/``FNDA``, or ``FNL``/``FNA``
  in its newer form) and groups them under a test name (``TN``) where the tool
  gives one. Most give none.

What counts as having run
-------------------------
A line of the function's body did. A ``def`` line runs when its module is
imported, so it is no evidence; a function whose whole body stands on that
line is counted as run only where a test is named for it, and is otherwise
left undecided (``ran`` is None). So is a function with no line that can run.

Joining a report to the map
---------------------------
Files: by path. A report made elsewhere holds another machine's absolute
paths, so the one leading part that makes most of them match is cut off.

Functions: the recorded line lies inside the map's function and the last word
of both names agrees; the innermost such function wins. A name that agrees
with nothing (``(anonymous_3)``, a mangled one) is joined only when it is the
only record of its line and a function of the map starts there.

Tests: by dotted name, ``tests/test_a.py::TestC::test_m[x]`` and
``tests.test_a.TestC.test_m`` alike, whole words from the right, and only when
one test answers to it.

Whatever joins to nothing is counted, never guessed: many of them mean that
the report is of another revision.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Collection, Iterable, Mapping, Optional, Sequence


class CoverageReportError(ValueError):
    """The file is not a report this module can answer from; the message says why."""


@dataclass(frozen=True)
class RecordedFunction:
    """One function as a report names it."""

    path: str
    line: int
    name: str
    #: None: the report cannot say (see the module docstring).
    ran: Optional[bool]
    #: The tests the report names for it, as it names them.
    tests: frozenset[str] = frozenset()


@dataclass(frozen=True)
class CoverageReport:
    tool: str
    functions: tuple[RecordedFunction, ...]

    @property
    def test_names(self) -> frozenset[str]:
        return frozenset().union(*(one.tests for one in self.functions))


# ── reading ─────────────────────────────────────────────────────────────────

def read_coverage_report(path: Path) -> CoverageReport:
    """Read ``path``, a coverage.py JSON report or an LCOV file."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise CoverageReportError(f"cannot read {path}: {error.strerror or error}") from error
    if text.lstrip().startswith("{"):
        return _read_coverage_py(text)
    if re.search(r"^SF:", text, re.MULTILINE):
        return _read_lcov(text)
    raise CoverageReportError(
        f"{path} is neither coverage.py's JSON report (`coverage json`) nor an LCOV file")


def _read_coverage_py(text: str) -> CoverageReport:
    try:
        files = json.loads(text)["files"]
        found = [
            _coverage_py_function(path, name, region)
            for path, entry in files.items()
            for name, region in entry["functions"].items()
            if name  # "" holds what stands outside every function
        ]
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise CoverageReportError(
            "this JSON file does not list functions as coverage.py's report does; "
            "make it with `coverage json --show-contexts` (7.18 is known to do; older "
            "versions may leave out where a function starts)"
        ) from error
    return CoverageReport("coverage.py", tuple(found))


def _coverage_py_function(path: str, name: str, region: Mapping[str, Any]) -> RecordedFunction:
    start = region["start_line"]
    ran_lines = region["executed_lines"]
    tests = frozenset(
        test.rsplit("|", 1)[0]
        for names in region.get("contexts", {}).values() for test in names if test)
    if tests or any(line > start for line in ran_lines):
        ran: Optional[bool] = True
    elif ran_lines or not region["missing_lines"]:
        ran = None
    else:
        ran = False
    return RecordedFunction(path, start, name, ran, tests)


def _read_lcov(text: str) -> CoverageReport:
    counts: Counter[tuple[str, int, str]] = Counter()
    tests: dict[tuple[str, int, str], set[str]] = defaultdict(set)
    test = path = row = ""
    lines: dict[str, int] = {}

    def count(name: str, line: Optional[int], runs: str) -> None:
        if line is None:
            return
        key = (path, line, name)
        counts[key] += int(runs)
        if test and int(runs):
            tests[key].add(test)

    try:
        for row in text.splitlines():
            tag, _, rest = row.partition(":")
            if tag == "TN":
                test = rest.strip()
            elif tag == "SF":
                path, lines = rest.strip(), {}
            elif tag == "FN":
                # FN:<first line>,[<last line>,]<name>; a C++ name may hold commas.
                first, _, name = rest.partition(",")
                lines[re.sub(r"^\d+,", "", name)] = int(first)
            elif tag == "FNDA":
                runs, _, name = rest.partition(",")
                count(name, lines.get(name), runs)
            elif tag == "FNL":
                index, first, *_ = rest.split(",")
                lines[index] = int(first)
            elif tag == "FNA":
                index, runs, name = rest.split(",", 2)
                count(name, lines.get(index), runs)
    except ValueError as error:
        raise CoverageReportError(f"this LCOV file has a line it should not: {row[:80]}") from error
    if not counts:
        raise CoverageReportError(
            "this LCOV file counts lines and no functions (it has no FNDA or FNA line), "
            "so it cannot say which functions ran")
    return CoverageReport("LCOV", tuple(
        RecordedFunction(where, line, name, runs > 0, frozenset(tests.get((where, line, name), ())))
        for (where, line, name), runs in counts.items()))


# ── joining ─────────────────────────────────────────────────────────────────

def _last_word(name: str) -> str:
    return re.split(r"[.:#/]+", re.sub(r"[(<].*", "", name))[-1]


def _cut_to_map(paths: Iterable[str], known: Collection[str]) -> dict[str, str]:
    """Each report path that names a file of the map, with that file."""
    paths = [path.replace("\\", "/") for path in paths]
    found = {path: path for path in paths if path in known}
    leading: Counter[str] = Counter()
    for path in paths:
        parts = path.split("/")
        for cut in range(1, len(parts)):
            if "/".join(parts[cut:]) in known:
                leading["/".join(parts[:cut]) + "/"] += 1
    if leading and not found:
        root = max(leading, key=lambda one: (leading[one], -len(one)))
        found = {path: path[len(root):] for path in paths
                 if path.startswith(root) and path[len(root):] in known}
    return found


@dataclass
class Observed:
    """What a report says of the map's functions, by node id."""

    ran: dict[str, Optional[bool]] = field(default_factory=dict)
    tests: dict[str, set[str]] = field(default_factory=dict)
    #: Records that name no function of the map.
    unmatched: int = 0


def observe(report: CoverageReport, functions: Sequence[Mapping[str, Any]]) -> Observed:
    """Join ``report`` to the map's ``functions`` (nodes with a path and a span)."""
    by_file: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for node in functions:
        by_file[node["path"]].append(node)
    files = _cut_to_map(dict.fromkeys(one.path for one in report.functions), by_file)
    on_line = Counter((one.path, one.line) for one in report.functions)
    seen = Observed()
    for one in report.functions:
        node = _function_at(one, by_file.get(files.get(one.path.replace("\\", "/"), ""), ()),
                            alone=on_line[(one.path, one.line)] == 1)
        if node is None:
            seen.unmatched += 1
            continue
        before = seen.ran.get(node["id"])
        seen.ran[node["id"]] = one.ran if before is None else before or bool(one.ran)
        seen.tests.setdefault(node["id"], set()).update(one.tests)
    return seen


def _function_at(one: RecordedFunction, nodes: Iterable[Mapping[str, Any]], *,
                 alone: bool) -> Optional[Mapping[str, Any]]:
    around = [node for node in nodes
              if node["span"]["start_line"] <= one.line <= node["span"]["end_line"]]
    word = _last_word(one.name)
    named = [node for node in around if _last_word(node["name"]) == word]
    if not named and alone:
        named = [node for node in around if node["span"]["start_line"] == one.line]
        if len(named) > 1:
            return None
    return max(named, key=lambda node: node["span"]["start_line"], default=None)


def _dotted(name: str) -> str:
    name = re.sub(r"\[.*\]$", "", name)
    path, mark, rest = name.partition("::")
    if mark:
        name = str(PurePosixPath(path).with_suffix("")) + "." + rest
    return name.replace("::", ".").replace("/", ".")


class TestNames:
    """Finds the map's test a report's test name means."""

    __test__ = False  # not a test class, whatever its name says to pytest

    def __init__(self, tests: Iterable[Mapping[str, Any]]) -> None:
        self._by_word: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for node in tests:
            dotted = _dotted(f"{node['path']}::{node['name']}")
            self._by_word[dotted.rsplit(".", 1)[-1]].append((dotted, node["id"]))

    def all_of(self, name: str) -> list[str]:
        """Every test ``name`` can mean."""
        asked = _dotted(name)
        return [test for dotted, test in self._by_word.get(asked.rsplit(".", 1)[-1], ())
                if f".{dotted}".endswith(f".{asked}") or f".{asked}".endswith(f".{dotted}")]

    def the_one(self, name: str) -> Optional[str]:
        found = self.all_of(name)
        return found[0] if len(found) == 1 else None


def same_test(asked: str, recorded: str) -> bool:
    """``recorded``, a report's test, is what the user calls ``asked``."""
    return f".{_dotted(recorded)}".endswith(f".{_dotted(asked)}")


# ── comparing ───────────────────────────────────────────────────────────────

@dataclass
class Comparison:
    """The map's functions by what the graph and the report say of them."""

    both: list[str] = field(default_factory=list)
    ran_only: list[str] = field(default_factory=list)
    reached_only: list[str] = field(default_factory=list)
    neither: list[str] = field(default_factory=list)
    #: In the report, which cannot say whether it ran.
    undecided: list[str] = field(default_factory=list)
    not_in_report: list[str] = field(default_factory=list)
    #: (test, function) pairs that ran, of tests the map has; and those of them
    #: the graph holds as well.
    pairs_ran: int = 0
    pairs_held: int = 0
    #: The report's tests that are no test of the map.
    unknown_tests: int = 0


def compare(
    reached: Mapping[str, Collection[str]], observed: Observed, names: TestNames,
    *, graph_tests: Optional[Collection[str]] = None,
    report_tests: Optional[Collection[str]] = None,
) -> Comparison:
    """Sort every function of ``reached`` (function id -> the tests that reach
    it). With ``graph_tests`` and ``report_tests``, one test's names on either
    side, only what those tests reach and ran counts."""
    result = Comparison()
    meant = {name: names.the_one(name) for name in frozenset().union(*observed.tests.values())}
    result.unknown_tests = sum(test is None for test in meant.values())
    for function, tests in reached.items():
        is_reached = bool(tests) if graph_tests is None else not set(tests).isdisjoint(graph_tests)
        if function not in observed.ran:
            result.not_in_report.append(function)
            continue
        ran = observed.ran[function]
        ran_by = observed.tests[function]
        if report_tests is not None:
            ran = not ran_by.isdisjoint(report_tests)
            ran_by = ran_by.intersection(report_tests)
        known = {meant[name] for name in ran_by} - {None}
        result.pairs_ran += len(known)
        result.pairs_held += len(known.intersection(tests))
        if ran is None:
            result.undecided.append(function)
        elif ran:
            (result.both if is_reached else result.ran_only).append(function)
        else:
            (result.reached_only if is_reached else result.neither).append(function)
    return result
