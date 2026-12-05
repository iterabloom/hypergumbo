# SPDX-License-Identifier: AGPL-3.0-or-later
"""When a recorded pass may stand in for running a test file again.

``smart-test`` selects against the merge-base with dev, so a second run on one
branch selects the whole branch change again however little moved since the
first. A test file that passed on an earlier state of the tree need not run
again if nothing it depends on differs since. This module holds the rules; it
runs no git and reads no file (``scripts/coverage-select`` gathers the facts).

ONLY A CHANGE THAT MODIFIES TEST FILES IS JUDGED (:func:`judge`). The delta
between the recorded state and the current one (:func:`delta`, over
:class:`~hypergumbo_core.run_state.TreeState`) may hold test files that exist
on both sides, the manifest and tracker data. Any other path (source, a
conftest, a helper, a fixture file, configuration, a document) and any test
file ADDED or DELETED makes the record unusable: tests exist that look at the
set of test files, and no record says which. What a judged delta reaches is
the caller's to gather (the stored graph's dependents of the modified files,
the files that mention them, the tests recorded reading them).

A RECORD VOUCHES FOR A FILE ONLY IF THE FILE RAN WHOLE AND PASSED
(:func:`passed_whole`), and only a record of this checkout and environment
that says which tests reported and lost no worker is asked (:func:`refusal`).
"Every reported test passed" is not that: see
:func:`~hypergumbo_core.selection_log.outcome_facts`. A run that was stopped
early still vouches for the files that had finished: a red run is the one
whose rerun is worth sparing.

THE COVERAGE GATE MUST NOT TURN GREEN ON A SKIP. The gate reads the lines the
run's tests executed in the changed source files; a skipped file's lines are
missing from this run's data. A record therefore keeps, for the gated files,
the lines each test file ran (:func:`keep`), and :func:`carried` hands back
the lines of the files skipped now. Lines that no test file can be shown to
run get the cautious answer:

- lines run under no test (coverage's empty context) are of two kinds that
  the data does not tell apart: a module's own top-level statements, which
  run whenever anything imports it, and function bodies some test file
  called while it was being collected. Only the first kind is carried
  (:func:`import_time_lines` reads them off the source), and only for a
  module some skipped test file ran another line of, which shows that file
  imports it. A body run at collection is the calling file's to show again;
- lines run inside a shared fixture or a cached function (the ``|shared|``
  contexts) are never carried: nothing here says which tests used them.

A FILE THE GATE READS MUST NOT DROP OUT OF ITS REPORT. A coverage report
leaves out a file it has no data for, and a report of nothing passes. So a
record says which gated files its run measured at all (``measured``), the
caller names each of them in the data the gate reads even when no line is
carried for it, and a record that kept coverage for other files than the gate
reads now is not used (:func:`gate_refusal`).

So the gate after a skip can be red where a whole run would be green (the
record could not vouch for a line), and the caller says so. The rules above
are what keeps it from being green where a whole run would be red: a carried
line was run by a file whose inputs have not changed, or is a top-level
statement of a module such a file imports.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import Callable, Collection, Iterable, Mapping, Optional

from hypergumbo_core.run_state import TreeState

#: The test manifest: rewritten by every run, read by CI, not an input of a test.
MANIFEST = ".ci/affected-tests.txt"

#: Coverage contexts that name a shared fixture or a cached function, not a test.
SHARED_CONTEXT = "|shared|"

Difference = tuple[Optional[str], Optional[str]]


def delta(
    a: TreeState,
    b: TreeState,
    *,
    token_at: Callable[[str, str], Optional[str]],
    committed: Callable[[str, str], Iterable[str]],
) -> dict[str, Difference]:
    """Each path that holds something else in ``b`` than in ``a``, with what
    it holds on either side (``None``: no such file there).

    ``committed(x, y)`` names the paths that differ between two commits and
    ``token_at(commit, path)`` what a commit holds at a path, spelled as the
    states spell it. A path is compared only if a commit or a side's
    uncommitted change names it; every other path is the same on both sides.
    """
    named = {*a.differing, *b.differing}
    if a.head != b.head:
        named.update(committed(a.head, b.head))
    found: dict[str, Difference] = {}
    for path in sorted(named):
        before, after = _token(a, path, token_at), _token(b, path, token_at)
        if before != after:
            found[path] = (before, after)
    return found


def _token(
    state: TreeState, path: str, token_at: Callable[[str, str], Optional[str]],
) -> Optional[str]:
    if path in state.differing:
        return state.differing[path]
    return token_at(state.head, path)


def is_inert(path: str) -> bool:
    """Whether a difference at ``path`` is no input of any test: the manifest
    or tracker data."""
    return path == MANIFEST or (path.endswith(".ops") and "/.ops/" in f"/{path}")


@dataclass(frozen=True)
class Judgement:
    """Whether a delta can be judged, and the test files it modifies.
    ``why`` says what made it unusable (empty when ``usable``)."""

    usable: bool
    modified_tests: tuple[str, ...] = ()
    why: str = ""


def judge(
    differences: Mapping[str, Difference], *, is_test_file: Callable[[str], bool],
) -> Judgement:
    """Apply the rule of the module docstring to a :func:`delta`."""
    modified: list[str] = []
    for path in sorted(differences):
        if is_inert(path):
            continue
        if not is_test_file(path):
            return Judgement(False, why=f"{path} differs and is not a test file")
        before, after = differences[path]
        if before is None or after is None:
            return Judgement(False, why=f"{path} was added or deleted")
        modified.append(path)
    return Judgement(True, tuple(modified))


def refusal(row: Mapping[str, object], *, environment: str, root: str) -> Optional[str]:
    """Why the run record ``row`` vouches for nothing in the checkout ``root``
    under ``environment``, or ``None``."""
    outcome = row.get("outcome")
    if row.get("root") != root:
        # One log serves every checkout, and a worktree's tests can import
        # another checkout's installed code: content alone does not say.
        return "it was made in another checkout"
    if not isinstance(row.get("state"), str) or not isinstance(row.get("differing"), dict):
        return "it does not name the tree it started on"
    if row.get("environment") != environment:
        return "it was made under another environment"
    if not isinstance(outcome, dict) or not isinstance(outcome.get("not_reported_files"), list):
        return "it does not say which tests reported"
    if outcome.get("crashed_workers"):
        # A dead worker's coverage is lost while its earlier tests read as passed.
        return "a worker died during its run"
    if outcome.get("stopped") == "interrupted":
        # Interrupted from outside, the session ends without the orderly
        # close in which its parts report; a stop the session made itself
        # (the early stop, a count stop) names its own reason and is orderly.
        return "its run was interrupted"
    if not isinstance(row.get("kept"), str):
        return "it kept no coverage"
    return None


def passed_whole(row: Mapping[str, object]) -> frozenset[str]:
    """The test files ``row`` vouches for: those that ran whole and passed
    (in ``ran_files``, with no failed test, no test that never reported and
    none deselected), and those it skipped itself because an earlier record
    vouched for them."""
    ran, failed, outcome = row.get("ran_files"), row.get("failed"), row.get("outcome")
    if not isinstance(ran, list) or not isinstance(failed, list) or not isinstance(outcome, dict):
        return frozenset()
    silent, deselected = outcome.get("not_reported_files"), outcome.get("deselected_files")
    if not isinstance(silent, list) or not isinstance(deselected, list):
        return frozenset()
    spoiled = {str(test).split("::", 1)[0] for test in failed} | set(silent) | set(deselected)
    skipped = row.get("skipped")
    carried_over = skipped.get("files") if isinstance(skipped, dict) else None
    return (frozenset(str(path) for path in ran) - spoiled) | frozenset(
        str(path) for path in (carried_over if isinstance(carried_over, list) else ()))


def skippable(
    selected: Iterable[str], good: Collection[str], affected: Collection[str],
) -> list[str]:
    """The selected files a record vouches for: good there, and not reached
    by what changed since. In the order selected."""
    return [path for path in selected if path in good and path not in affected]


@dataclass(frozen=True)
class KeptLines:
    """The part of a run's coverage a record keeps, for the gated source
    files: ``by_test[source][test file]`` are the lines the file's tests ran,
    ``at_import[source]`` the lines run under no test. ``gated`` are the
    files the run was asked to keep for, and ``measured`` those of them the
    run's data mentions at all, under any context."""

    by_test: Mapping[str, Mapping[str, frozenset[int]]] = field(default_factory=dict)
    at_import: Mapping[str, frozenset[int]] = field(default_factory=dict)
    gated: frozenset[str] = frozenset()
    measured: frozenset[str] = frozenset()


def keep(
    rows: Iterable[tuple[str, str, Iterable[int]]], gated: Collection[str],
) -> KeptLines:
    """Build the kept part from ``(source file, coverage context, lines)``
    rows, for the files in ``gated`` only. A test's context is its node id
    with a phase suffix; the shared contexts are left out (module docstring)."""
    by_test: dict[str, dict[str, set[int]]] = {}
    at_import: dict[str, set[int]] = {}
    measured: set[str] = set()
    for source, context, lines in rows:
        if source not in gated:
            continue
        measured.add(source)
        if context.startswith(SHARED_CONTEXT):
            continue
        if context == "":
            at_import.setdefault(source, set()).update(lines)
            continue
        test_file = context.split("|", 1)[0].split("::", 1)[0]
        by_test.setdefault(source, {}).setdefault(test_file, set()).update(lines)
    return KeptLines(
        {source: {test: frozenset(lines) for test, lines in per.items()}
         for source, per in by_test.items()},
        {source: frozenset(lines) for source, lines in at_import.items()},
        frozenset(gated), frozenset(measured),
    )


def import_time_lines(source: str) -> frozenset[int]:
    """The lines of a module's text that run when it is imported: all of it
    but the bodies of its functions (a ``def`` line and its decorators run;
    what the function does when called does not). Text that does not parse
    has none: nothing is claimed about it."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return frozenset()
    lines = set(range(1, len(source.splitlines()) + 1))
    headers: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # A decorated first statement's line is its def or class line:
            # its decorators above it are body too.
            first = node.body[0]
            start = min([first.lineno, *(d.lineno for d in getattr(first, "decorator_list", ()))])
            lines.difference_update(range(start, (node.end_lineno or 0) + 1))
            headers.add(node.lineno)
        elif isinstance(node, ast.Lambda) and node.body.lineno > node.lineno:
            lines.difference_update(range(node.body.lineno, (node.body.end_lineno or 0) + 1))
    # A def nested in a function body is no header of the module: its line
    # went with the body it is in.
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for inner in ast.walk(node):
                if inner is not node and isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    headers.discard(inner.lineno)
    return frozenset(lines | headers)


def gate_refusal(kept: KeptLines, gated: Collection[str]) -> Optional[str]:
    """Why ``kept`` cannot feed a gate that reads ``gated``, or ``None``: it
    must have been kept for every one of those files, or a file it knows
    nothing of would pass as "no data"."""
    unknown = sorted(set(gated) - kept.gated)
    if unknown:
        return f"it kept no coverage for {unknown[0]}, which the gate reads now"
    return None


def carried(
    kept: KeptLines, skipped: Collection[str], import_lines: Mapping[str, Collection[int]],
) -> dict[str, frozenset[int]]:
    """The lines ``kept`` vouches for when ``skipped`` do not run: what those
    files' tests ran, and, where one of them ran a line of a module, the
    module's top-level lines among those run under no test
    (``import_lines[source]``: :func:`import_time_lines` of its text)."""
    out: dict[str, frozenset[int]] = {}
    for source, per in kept.by_test.items():
        ran = frozenset().union(*(lines for test, lines in per.items() if test in skipped))
        if ran:
            at_import = kept.at_import.get(source, frozenset())
            out[source] = ran | (at_import & frozenset(import_lines.get(source, ())))
    return out


def merged(fresh: KeptLines, old: KeptLines, skipped: Collection[str]) -> KeptLines:
    """What a run that skipped ``skipped`` keeps: its own lines, and the old
    record's lines for the skipped files, so the next run can skip them too."""
    by_test = {source: dict(per) for source, per in fresh.by_test.items()}
    at_import = dict(fresh.at_import)
    for source, per in old.by_test.items():
        taken = {test: lines for test, lines in per.items() if test in skipped}
        if taken:
            by_test.setdefault(source, {}).update(taken)
            at_import[source] = (at_import.get(source, frozenset())
                                 | old.at_import.get(source, frozenset()))
    # What the skipped files' run measured is taken whole: which of those
    # files a skipped test imports is not known, and a file wrongly left out
    # would drop from the gate's report.
    measured = fresh.measured | (old.measured if skipped else frozenset())
    return KeptLines(by_test, at_import, fresh.gated, measured)


def to_json(kept: KeptLines) -> dict[str, object]:
    """``kept`` as JSON-ready data, line sets as sorted ``[first, last]`` runs."""
    return {
        "by_test": {source: {test: _runs(lines) for test, lines in sorted(per.items())}
                    for source, per in sorted(kept.by_test.items())},
        "at_import": {source: _runs(lines) for source, lines in sorted(kept.at_import.items())},
        "gated": sorted(kept.gated),
        "measured": sorted(kept.measured),
    }


def from_json(data: Mapping[str, object]) -> KeptLines:
    """The inverse of :func:`to_json`. Anything not of that shape reads as
    nothing kept."""
    by_test, at_import = data.get("by_test"), data.get("at_import")
    if not isinstance(by_test, dict) or not isinstance(at_import, dict):
        return KeptLines()
    return KeptLines(
        {str(source): {str(test): _lines(runs) for test, runs in per.items()}
         for source, per in by_test.items() if isinstance(per, dict)},
        {str(source): _lines(runs) for source, runs in at_import.items()},
        _names(data.get("gated")), _names(data.get("measured")),
    )


def _names(listed: object) -> frozenset[str]:
    return frozenset(str(name) for name in listed) if isinstance(listed, list) else frozenset()


def _runs(lines: Iterable[int]) -> list[list[int]]:
    runs: list[list[int]] = []
    for line in sorted(lines):
        if runs and line == runs[-1][1] + 1:
            runs[-1][1] = line
        else:
            runs.append([line, line])
    return runs


def _lines(runs: object) -> frozenset[int]:
    if not isinstance(runs, list):
        return frozenset()
    return frozenset(
        line for run in runs if isinstance(run, list) and len(run) == 2
        for line in range(int(run[0]), int(run[1]) + 1)
    )
