# SPDX-License-Identifier: AGPL-3.0-or-later
"""``coverage-select``'s pass-cache commands, run for real against a small repository.

``run-record --keep-coverage`` keeps the part of a run's coverage a later run
may lean on, ``pass-plan`` names the selected test files that record vouches
for, and ``pass-merge`` writes the coverage data the gate reads after a skip.
The rules are ``hypergumbo_core.pass_cache``'s and are unit-tested there; what
is pinned here is that the commands gather the facts those rules are given
(the tree, the record, the graph, the coverage data) as they really are.
"""
from __future__ import annotations

import gzip
import json
import subprocess
import sys
from pathlib import Path

import coverage
import pytest

_REPO = Path(__file__).resolve().parents[3]
_HELPER = _REPO / "scripts" / "coverage-select"

_SRC = "packages/p/src/p"
_TESTS = "packages/p/tests"
_A, _B, _C = f"{_TESTS}/test_a.py", f"{_TESTS}/test_b.py", f"{_TESTS}/test_c.py"
_HUB, _LEAF = f"{_SRC}/hub.py", f"{_SRC}/leaf.py"

#: test_c imports test_a (a helper), and nothing else joins two test files.
_GRAPH = {
    "nodes": [
        {"id": "hub", "path": _HUB}, {"id": "leaf", "path": _LEAF},
        {"id": "ta", "path": _A}, {"id": "tb", "path": _B}, {"id": "tc", "path": _C},
    ],
    "edges": [{"src": "ta", "dst": "hub"}, {"src": "tb", "dst": "hub"},
              {"src": "tb", "dst": "leaf"}, {"src": "tc", "dst": "ta"}],
}


def _git(root: Path, *argv: str) -> str:
    done = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",  # noqa: S607
         "-c", "user.name=t", "-c", "user.email=t@example.invalid", *argv],
        cwd=str(root), capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _helper(repo: Path, *argv: str,
            env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    logs = repo.parent / "logs"
    return subprocess.run(
        [sys.executable, str(_HELPER), "--repo-root", str(repo),
         "--index", str(logs / "index.sqlite"), "--runs", str(logs / "runs.jsonl"),
         "--stale-log", str(logs / "stale.jsonl"), *argv],
        capture_output=True, text=True, cwd=str(repo), env=env)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A base commit, and a branch commit that changes both source files."""
    root = tmp_path / "repo"
    (root / _SRC).mkdir(parents=True)
    (root / _TESTS).mkdir(parents=True)
    (tmp_path / "logs").mkdir()
    (root / _HUB).write_text("H = 1\n")
    (root / _LEAF).write_text("L = 1\n")
    (root / _A).write_text("def helper():\n    return 1\n\ndef test_a():\n    pass\n")
    (root / _B).write_text("def test_b():\n    pass\n")
    (root / _C).write_text("from test_a import helper\n\ndef test_c():\n    assert helper()\n")
    _git(root, "init", "-q", "-b", "work")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "one")
    _git(root, "branch", "base")
    (root / _HUB).write_text("H = 2\n" * 30)
    # Line 2 is a def, lines 3 and 4 its body, every other line top-level.
    (root / _LEAF).write_text("L = 2\ndef build():\n    x = 1\n    return x\n" + "L = 3\n" * 6)
    _git(root, "commit", "-q", "-am", "two")
    survey = tmp_path / "cache" / "results" / "tree1" / "build1" / "survey.json"
    survey.parent.mkdir(parents=True)
    survey.write_text(json.dumps(_GRAPH))
    assert _helper(root, "graph-store", "--survey", str(survey)).returncode == 0
    return root


#: What each test file runs, by coverage context. ``""`` is import time.
_COVERAGE = {
    "": {_HUB: [1, 2], _LEAF: [1]},
    f"{_A}::test_a|run": {_HUB: [10, 11]},
    f"{_B}::test_b|run": {_HUB: [20], _LEAF: [5]},
    f"{_C}::test_c|setup": {_HUB: [30]},
    "|shared|fixture|packages/p/tests::big": {_HUB: [40]},
}


def _coverage_db(repo: Path, contexts: dict, name: str = "cov.db") -> Path:
    db = repo.parent / name
    db.unlink(missing_ok=True)
    data = coverage.CoverageData(basename=str(db))
    for context, files in contexts.items():
        data.set_context(context)
        data.add_lines({str(repo / rel): lines for rel, lines in files.items()})
    data.write()
    return db


def _gated(repo: Path, *more: str) -> Path:
    """The gated list. ``more`` is remembered: the plan and the record of one
    test read the same list unless the test changes it between them."""
    listing = repo.parent / "gated.txt"
    if more or not listing.exists():
        listing.write_text("".join(f"{path}\n" for path in (_HUB, _LEAF, *more)))
    return listing


def _junit(repo: Path, failed: tuple[str, ...] = (), ran: tuple[str, ...] = (_A, _B, _C)) -> Path:
    cases = []
    for path in ran:
        name = Path(path).stem
        body = "<failure>boom</failure>" if path in failed else ""
        cases.append(f'<testcase classname="{path[:-3].replace("/", ".")}" '
                     f'name="{name}">{body}</testcase>')
    junit = repo.parent / "junit.xml"
    junit.write_text(f"<testsuites><testsuite>{''.join(cases)}</testsuite></testsuites>")
    return junit


def _outcome(repo: Path, **over: object) -> Path:
    out = repo.parent / "outcome.json"
    out.write_text(json.dumps({"to_run": 3, "not_reported": [], "deselected": [],
                               "stopped": None, "crashed_workers": 0, "exitstatus": 0, **over}))
    return out


def _plan(repo: Path, run_set: tuple[str, ...] = (_A, _B, _C)) -> tuple[str, list[str], dict | None]:
    """Run ``pass-plan``. Returns (what it printed, the skip list, the plan)."""
    listing = repo.parent / "run-set.txt"
    listing.write_text("".join(f"{path}\n" for path in run_set))
    skip, plan = repo.parent / "skip.txt", repo.parent / "plan.json"
    done = _helper(repo, "pass-plan", "--run-set", str(listing), "--base-branch", "base",
                   "--gated", str(_gated(repo)),
                   "--begun-out", str(repo.parent / "begin.json"),
                   "--out-skip", str(skip), "--out-plan", str(plan))
    assert done.returncode == 0, done.stderr
    return (done.stdout.strip(), skip.read_text().split(),
            json.loads(plan.read_text()) if plan.exists() else None)


def _record(repo: Path, *, contexts: dict | None = None, failed: tuple[str, ...] = (),
            ran: tuple[str, ...] = (_A, _B, _C), planned: bool = False,
            outcome: dict | None = None, kind: str = "selected") -> dict:
    """Record one run that starts on the tree as it stands. Returns its row."""
    if not planned:
        _plan(repo)
    argv = ["--junit", str(_junit(repo, failed, ran)), "run-record", "--kind", kind,
            "--exit", "1" if failed else "0", "--base-branch", "base",
            "--begun", str(repo.parent / "begin.json"),
            "--outcome", str(_outcome(repo, **(outcome or {}))),
            "--keep-coverage", str(_coverage_db(repo, contexts or _COVERAGE)),
            "--gated", str(_gated(repo))]
    if planned:
        argv += ["--plan", str(repo.parent / "plan.json")]
    done = _helper(repo, *argv)
    assert done.returncode == 0, done.stderr
    return _rows(repo)[-1]


def _rows(repo: Path) -> list[dict]:
    return [json.loads(ln) for ln in (repo.parent / "logs" / "runs.jsonl").read_text().splitlines()]


def _kept(repo: Path, digest: str) -> dict:
    with gzip.open(repo.parent / "logs" / "runs.d" / f"{digest}.kept.json.gz", "rt") as fh:
        return json.load(fh)


def _edit(repo: Path, rel: str, text: str = "\n# edited\n") -> None:
    with (repo / rel).open("a") as fh:
        fh.write(text)


# ── what a record keeps ──────────────────────────────────────────────────────

def test_a_record_keeps_the_gated_files_lines_by_test_file(repo: Path) -> None:
    row = _record(repo)
    assert row["root"] == str(repo) and row["skipped"] is None
    assert _kept(repo, row["kept"]) == {
        "by_test": {
            _HUB: {_A: [[10, 11]], _B: [[20, 20]], _C: [[30, 30]]},
            _LEAF: {_B: [[5, 5]]},
        },
        "at_import": {_HUB: [[1, 2]], _LEAF: [[1, 1]]},
        "gated": [_HUB, _LEAF], "measured": [_HUB, _LEAF], "shared": {}, "users": {},
    }, "no shared-fixture context (no record of its users), and each line under the file whose test ran it"


def test_a_record_keeps_nothing_it_was_not_asked_to(repo: Path) -> None:
    """No coverage data, no gated list, or a tree read after the run."""
    _plan(repo)
    common = ["run-record", "--kind", "selected", "--exit", "0", "--base-branch", "base"]
    begun = ["--begun", str(repo.parent / "begin.json")]
    db, gated = str(_coverage_db(repo, _COVERAGE)), str(_gated(repo))
    for extra in ([*begun, "--gated", gated],
                  [*begun, "--keep-coverage", db],
                  [*begun, "--keep-coverage", str(repo.parent / "absent.db"), "--gated", gated],
                  ["--keep-coverage", db, "--gated", gated]):
        assert _helper(repo, *common, *extra).returncode == 0
    assert [row["kept"] for row in _rows(repo)] == [None, None, None, None]


def test_a_stopped_run_keeps_what_its_workers_wrote(repo: Path) -> None:
    """A stopped run leaves no combined data file, only one part per worker
    beside it. A part an EARLIER run left there is not this run's."""
    import os

    stale = _coverage_db(repo, {f"{_A}::test_a|run": {_HUB: [99]}}, "cov.db.host.pid1.stale")
    os.utime(stale, (1_000_000_000, 1_000_000_000))
    _plan(repo)
    _coverage_db(repo, {"": {_HUB: [1]}, f"{_A}::test_a|run": {_HUB: [10]}}, "cov.db.host.pid2.x")
    _coverage_db(repo, {"": {_HUB: [2]}, f"{_B}::test_b|run": {_HUB: [20]}}, "cov.db.host.pid3.y")
    done = _helper(repo, "run-record", "--kind", "selected", "--exit", "1", "--base-branch", "base",
                   "--begun", str(repo.parent / "begin.json"),
                   "--keep-coverage", str(repo.parent / "cov.db"), "--gated", str(_gated(repo)))
    assert done.returncode == 0, done.stderr
    assert _kept(repo, _rows(repo)[-1]["kept"]) == {
        "by_test": {_HUB: {_A: [[10, 10]], _B: [[20, 20]]}},
        "at_import": {_HUB: [[1, 2]]},
        "gated": [_HUB, _LEAF], "measured": [_HUB], "shared": {}, "users": {},
    }


def test_a_combined_data_file_is_read_alone(repo: Path) -> None:
    """Parts beside a combined file are leftovers, whenever they were written."""
    _plan(repo)
    _coverage_db(repo, {f"{_A}::test_a|run": {_HUB: [99]}}, "cov.db.host.pid2.x")
    row = _record(repo, planned=False)
    assert 99 not in [line for run in _kept(repo, row["kept"])["by_test"][_HUB][_A]
                      for line in run]


# ── what a plan skips ────────────────────────────────────────────────────────

def test_an_unchanged_tree_skips_every_file_that_passed(repo: Path) -> None:
    row = _record(repo)
    said, skip, plan = _plan(repo)
    assert skip == [_A, _B, _C]
    assert said.startswith("Pass cache skipped 3 of 3 test file(s): each passed in the run "
                           f"recorded at {row['at']} (state {row['state'][:12]})")
    assert "--no-pass-cache" in said
    assert plan is not None
    assert (plan["from_state"], plan["from_at"], plan["kept"]) == (
        row["state"], row["at"], row["kept"])
    assert plan["state"] == row["state"], "the same content is the same state"
    assert plan["carried"] == {_HUB: [[1, 2], [10, 11], [20, 20], [30, 30]],
                               _LEAF: [[1, 1], [5, 5]]}
    assert plan["measured"] == [_HUB, _LEAF]


def test_a_modified_test_file_runs_with_what_depends_on_it(repo: Path) -> None:
    """test_c imports test_a: the stored graph holds the edge."""
    _record(repo)
    _edit(repo, _A)
    said, skip, plan = _plan(repo)
    assert skip == [_B]
    assert said.startswith("Pass cache skipped 1 of 3")
    assert plan is not None and plan["carried"] == {_HUB: [[1, 2], [20, 20]],
                                                    _LEAF: [[1, 1], [5, 5]]}


def test_an_import_the_graph_is_too_old_to_hold_is_found_by_the_mention(repo: Path) -> None:
    """test_b came to import test_a after the graph was made, and was recorded
    passing with that import. A later edit of test_a reaches it."""
    _edit(repo, _B, "\nfrom test_a import helper  # noqa\n")
    _record(repo)
    _edit(repo, _A)
    _said, skip, _plan_ = _plan(repo)
    assert skip == [], "test_b mentions test_a; test_c depends on it in the graph"


def test_a_modified_test_file_the_graph_has_never_seen_still_runs(repo: Path) -> None:
    """Written after the graph was made, recorded passing, then edited. The
    graph has no node for it and nothing mentions it: it runs because it is
    the change."""
    new = f"{_TESTS}/test_d.py"
    (repo / new).write_text("def test_newer():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "a test file the graph does not hold")
    _record(repo, ran=(_A, _B, _C, new))
    _edit(repo, new)
    _said, skip, _plan_ = _plan(repo, run_set=(_A, _B, _C, new))
    assert skip == [_A, _B, _C]


def test_a_file_that_failed_or_ran_in_part_is_not_skipped(repo: Path) -> None:
    _record(repo, failed=(_B,), outcome={"deselected": [f"{_C}::test_c"]})
    _said, skip, _plan_ = _plan(repo)
    assert skip == [_A]


def test_a_run_stopped_early_vouches_for_the_files_that_finished(repo: Path) -> None:
    _record(repo, failed=(_A,), ran=(_A, _B), outcome={
        "stopped": "fail-grace: stopped 15s after the first failure",
        "not_reported": [f"{_C}::test_c"]})
    _said, skip, _plan_ = _plan(repo)
    assert skip == [_B]


def test_a_file_the_record_never_ran_is_not_skipped(repo: Path) -> None:
    _record(repo, ran=(_A, _B))
    _said, skip, _plan_ = _plan(repo)
    assert skip == [_A, _B]


@pytest.mark.parametrize("change, why", [
    ("source", f"{_HUB} differs and is not a test file"),
    ("added", f"{_TESTS}/test_new.py was added or deleted"),
    ("deleted", f"{_B} was added or deleted"),
    ("conftest", f"{_TESTS}/conftest.py differs and is not a test file"),
    ("mode", "scripts/tool differs and is not a test file"),
])
def test_a_delta_that_is_more_than_modified_tests_uses_no_record(
        repo: Path, change: str, why: str) -> None:
    (repo / "scripts").mkdir()
    (repo / "scripts/tool").write_text("#!/bin/sh\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "a script")
    row = _record(repo)
    if change == "source":
        _edit(repo, _HUB, "H = 3\n")
    elif change == "added":
        (repo / _TESTS / "test_new.py").write_text("def test_new():\n    pass\n")
    elif change == "deleted":
        (repo / _B).unlink()
    elif change == "conftest":
        (repo / _TESTS / "conftest.py").write_text("")
    else:
        (repo / "scripts/tool").chmod(0o755)
    said, skip, plan = _plan(repo)
    assert skip == [] and plan is None
    assert said == f"Pass cache not used: the run recorded at {row['at']} cannot vouch ({why})"


def test_a_body_run_at_collection_is_not_lent_as_an_import_line(repo: Path) -> None:
    """Lines 3 and 4 of leaf.py are a function body some test file ran while
    it was collected. If that file is edited to stop, a whole run no longer
    runs them; the record's "run under no test" bucket still holds them."""
    contexts = {**_COVERAGE, "": {_HUB: [1, 2], _LEAF: [1, 2, 3, 4]}}
    _record(repo, contexts=contexts)
    _said, skip, plan = _plan(repo)
    assert skip == [_A, _B, _C] and plan is not None
    assert plan["carried"][_LEAF] == [[1, 2], [5, 5]], "the def line runs at import; its body does not"


#: A module whose import runs function bodies: a decorator defined and
#: applied at module level (lines 3, 4 and 6 run when ``g`` is decorated, 5
#: only when ``g`` is called), a cached function called at top level (12),
#: and a function no top-level statement calls (15).
_DECORATED = (
    "import functools\n"                       # 1
    "def deco(fn):\n"                          # 2
    "    @functools.wraps(fn)\n"               # 3
    "    def wrapper():\n"                     # 4
    "        return fn()\n"                    # 5
    "    return wrapper\n"                     # 6
    "@deco\n"                                  # 7
    "def g():\n"                               # 8
    "    return 1\n"                           # 9
    "@functools.lru_cache(maxsize=None)\n"     # 10
    "def cached():\n"                          # 11
    "    return 2\n"                           # 12
    "C = cached()\n"                           # 13
    "def build():\n"                           # 14
    "    return 3\n"                           # 15
)


def test_what_importing_a_skipped_files_module_runs_is_lent(repo: Path) -> None:
    """The recorded run ran 3, 4, 6 and 12 under no test, as the import
    did, and 15 under no test too, as a test file did while it was being
    collected. The text shows none of them to run at import. Imported now,
    under coverage, the module runs the first four and not 15: those are
    lent, 15 is not (that file may be the one that changed)."""
    (repo / _LEAF).write_text(_DECORATED)
    contexts = {**_COVERAGE, "": {_HUB: [1, 2], _LEAF: [*range(1, 5), 6, 7, 8, *range(10, 16)]},
                f"{_B}::test_b|run": {_HUB: [20], _LEAF: [5, 9]}}
    _record(repo, contexts=contexts)
    _said, skip, plan = _plan(repo)
    assert skip == [_A, _B, _C] and plan is not None
    assert plan["carried"][_LEAF] == [[1, 14]], (
        "the decorator's body and the cached body run at import; build's body does not")


def test_nothing_is_imported_for_a_module_no_skipped_file_ran(repo: Path) -> None:
    """Only test_b ran leaf.py, and it runs again: whether a whole run still
    imports leaf.py is the run's to show."""
    (repo / _LEAF).write_text(_DECORATED)
    contexts = {**_COVERAGE, "": {_HUB: [1, 2], _LEAF: [*range(1, 5), 6, 7, 8, *range(10, 15)]},
                f"{_B}::test_b|run": {_HUB: [20], _LEAF: [5, 9]}}
    _record(repo, contexts=contexts)
    _edit(repo, _B)
    _said, skip, plan = _plan(repo)
    assert skip == [_A, _C] and plan is not None
    assert _LEAF not in plan["carried"]


def test_a_module_that_cannot_be_imported_lends_only_what_its_text_shows(repo: Path) -> None:
    """The import raises: nothing measured is taken from it."""
    (repo / _LEAF).write_text(_DECORATED + "raise RuntimeError('no')\n")
    contexts = {**_COVERAGE, "": {_HUB: [1, 2], _LEAF: [*range(1, 5), 6, 7, 8, *range(10, 15)]},
                f"{_B}::test_b|run": {_HUB: [20], _LEAF: [5, 9]}}
    _record(repo, contexts=contexts)
    _said, skip, plan = _plan(repo)
    assert skip == [_A, _B, _C] and plan is not None
    assert plan["carried"][_LEAF] == [[1, 2], [5, 5], [7, 11], [13, 14]]


#: The coverage context of a cached function in hub.py, and the recorder's
#: name for it.
_CACHE_KEY = f"{_SRC}/hub.py::lookup"
_CACHE = f"|shared|cache|{_CACHE_KEY}"


def _reads(repo: Path, users: dict[str, list[str]], *, stale: bool = False) -> Path:
    """The recorder's directory as a run leaves it: one file naming the
    cached functions each test called. ``stale`` dates the file before any
    run of this test began."""
    from hypergumbo_core.started_programs import RECORDER_VERSION

    reads = repo.parent / "source-reads"
    reads.mkdir(exist_ok=True)
    part = reads / "gw0.json"
    part.write_text(json.dumps({
        "version": RECORDER_VERSION, "nested": {},
        "tests": {test: {"fixtures": [], "caches": caches} for test, caches in users.items()},
    }))
    if stale:
        __import__("os").utime(part, (1, 1))
    return reads


def _record_with_reads(repo: Path, users: dict[str, list[str]], contexts: dict, *,
                       stale: bool = False) -> dict:
    """Record one run whose recorder named ``users`` (written while it ran)."""
    _plan(repo)
    reads = _reads(repo, users, stale=stale)
    done = _helper(repo, "--junit", str(_junit(repo)), "run-record", "--kind", "selected",
                   "--exit", "0", "--base-branch", "base",
                   "--begun", str(repo.parent / "begin.json"),
                   "--outcome", str(_outcome(repo)),
                   "--keep-coverage", str(_coverage_db(repo, contexts)),
                   "--gated", str(_gated(repo)), "--source-reads", str(reads))
    assert done.returncode == 0, done.stderr
    return _rows(repo)[-1]


def test_a_cached_functions_lines_are_lent_when_every_user_is_skipped(repo: Path) -> None:
    """Line 50 ran inside a cached function test_b called; nobody else did."""
    row = _record_with_reads(repo, {f"{_B}::test_b": [_CACHE_KEY]},
                             {**_COVERAGE, _CACHE: {_HUB: [50]}})
    assert _kept(repo, row["kept"])["users"] == {_CACHE: [_B]}
    _said, skip, plan = _plan(repo)
    assert skip == [_A, _B, _C] and plan is not None
    assert [50, 50] in plan["carried"][_HUB]


def test_a_cached_functions_lines_are_not_lent_when_a_user_runs_again(repo: Path) -> None:
    """test_a used it too and runs again: what it filled is its run's to show."""
    _record_with_reads(repo, {f"{_B}::test_b": [_CACHE_KEY], f"{_A}::test_a": [_CACHE_KEY]},
                       {**_COVERAGE, _CACHE: {_HUB: [50]}})
    _edit(repo, _A)
    _said, skip, plan = _plan(repo)
    assert skip == [_B] and plan is not None
    assert all(50 not in range(a, b + 1) for a, b in plan["carried"][_HUB])


def test_a_recorder_file_older_than_the_run_names_no_user(repo: Path) -> None:
    """Left by another run: its users are not this run's."""
    row = _record_with_reads(repo, {f"{_B}::test_b": [_CACHE_KEY]},
                             {**_COVERAGE, _CACHE: {_HUB: [50]}}, stale=True)
    assert _kept(repo, row["kept"])["users"] == {}
    _said, _skip, plan = _plan(repo)
    assert plan is not None and all(50 not in range(a, b + 1) for a, b in plan["carried"][_HUB])


def test_a_record_kept_for_other_files_than_the_gate_reads_is_not_used(repo: Path) -> None:
    """A file the record knows nothing of would be absent from the gate's
    report, and a file that is absent cannot fail it."""
    row = _record(repo)
    _gated(repo, f"{_SRC}/new_module.py")
    said, skip, plan = _plan(repo)
    assert skip == [] and plan is None
    assert said == (f"Pass cache not used: the run recorded at {row['at']} cannot vouch "
                    f"(it kept no coverage for {_SRC}/new_module.py, which the gate reads now)")


def test_the_manifest_and_tracker_data_are_no_change(repo: Path) -> None:
    _record(repo)
    (repo / ".ci").mkdir()
    (repo / ".ci/affected-tests.txt").write_text("# rewritten\n")
    (repo / ".agent/tracker/.ops").mkdir(parents=True)
    (repo / ".agent/tracker/.ops/.WI-x.ops").write_text("op\n")
    _said, skip, _plan_ = _plan(repo)
    assert skip == [_A, _B, _C]


def test_a_committed_edit_is_the_same_tree_and_an_edit_taken_back_is_not(repo: Path) -> None:
    """The record was made on an uncommitted test edit. Committing it changes
    nothing; a later source edit taken back to the commit is still a tree the
    record was not made on only while it is there."""
    _edit(repo, _A)
    _record(repo)
    _git(repo, "commit", "-q", "-am", "the test edit")
    assert _plan(repo)[1] == [_A, _B, _C]
    _edit(repo, _HUB, "H = 3\n")
    assert _plan(repo)[1] == []
    _git(repo, "checkout", "--", _HUB)
    assert _plan(repo)[1] == [_A, _B, _C]


def test_a_record_made_on_a_mutant_does_not_vouch_for_the_clean_tree(repo: Path) -> None:
    _edit(repo, _HUB, "H = 'mutant'\n")
    row = _record(repo)
    _git(repo, "checkout", "--", _HUB)
    said, skip, _plan_ = _plan(repo)
    assert skip == [] and f"recorded at {row['at']} cannot vouch" in said


def test_with_no_stored_graph_a_modified_test_uses_no_record(repo: Path) -> None:
    """Nothing says what depends on it. An unchanged tree asks no graph."""
    _record(repo)
    (repo.parent / "logs" / "index.sqlite").unlink()
    assert _plan(repo)[1] == [_A, _B, _C]
    _edit(repo, _A)
    said, skip, _plan_ = _plan(repo)
    assert skip == [] and "no stored graph says what depends on the modified test files" in said


def test_only_a_self_selected_record_of_this_checkout_that_kept_coverage_is_asked(
        repo: Path) -> None:
    """An explicit run's record, another checkout's, and one that kept nothing
    are passed over without a word; with nothing left there is no plan."""
    _record(repo, kind="explicit")
    rows = repo.parent / "logs" / "runs.jsonl"
    elsewhere = {**_rows(repo)[0], "kind": "selected", "root": "/another/checkout"}
    nothing_kept = {**_rows(repo)[0], "kind": "selected", "kept": None}
    rows.write_text("".join(json.dumps(r) + "\n" for r in (*_rows(repo), elsewhere, nothing_kept)))
    assert _plan(repo) == ("", [], None)


def test_a_record_that_cannot_be_asked_says_why(repo: Path) -> None:
    row = _record(repo)
    rows = repo.parent / "logs" / "runs.jsonl"
    rows.write_text(json.dumps({**row, "environment": "another"}) + "\n")
    assert "it was made under another environment" in _plan(repo)[0]
    rows.write_text(json.dumps({**row, "head": "0" * 40}) + "\n")
    assert "git no longer has its commit" in _plan(repo)[0]
    rows.write_text(json.dumps({**row, "kept": "0" * 64}) + "\n")
    assert "its kept coverage is gone" in _plan(repo)[0]


def _git_that_cannot_hash(tmp: Path) -> dict[str, str]:
    """An environment whose ``git`` fails ``hash-object`` and is git for the
    rest. (A file made unreadable would do it for an ordinary user and not
    for root, which CI runs as.)"""
    import os
    import shutil

    shim = tmp / "shim"
    shim.mkdir()
    (shim / "git").write_text(
        "#!/usr/bin/env bash\n"
        'for word in "$@"; do\n'
        '    if [[ "$word" == hash-object ]]; then echo "fatal: simulated" >&2; exit 128; fi\n'
        "done\n"
        f'exec "{shutil.which("git")}" "$@"\n')
    (shim / "git").chmod(0o755)
    return {**os.environ, "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"}


@pytest.mark.parametrize("how", ["git cannot hash", "a newline in a name"])
def test_a_reading_of_the_tree_that_fails_leaves_no_file_to_stand_in_for_it(
        repo: Path, how: str) -> None:
    """A differing file that is there and cannot be named by its content. The
    helper exits 0 whatever happens, so what it LEAVES is what a caller goes
    by: here nothing, and above all not the files an earlier run left."""
    _record(repo)
    for name in ("begin.json", "plan.json"):
        (repo.parent / name).write_text('{"left": "by an earlier run"}')
    (repo.parent / "skip.txt").write_text(f"{_A}\n")
    env, said = None, "holds a newline"
    if how == "git cannot hash":
        (repo / "new.txt").write_text("x")
        env, said = _git_that_cannot_hash(repo.parent), "could not hash"
    else:
        (repo / "two\nlines.txt").write_text("x")
    listing = repo.parent / "run-set.txt"
    listing.write_text(f"{_A}\n{_B}\n")
    done = _helper(repo, "pass-plan", "--run-set", str(listing), "--base-branch", "base",
                   "--gated", str(_gated(repo)),
                   "--begun-out", str(repo.parent / "begin.json"),
                   "--out-skip", str(repo.parent / "skip.txt"),
                   "--out-plan", str(repo.parent / "plan.json"), env=env)
    assert done.returncode == 0 and said in done.stderr, done.stdout + done.stderr
    assert not (repo.parent / "begin.json").exists()
    assert not (repo.parent / "plan.json").exists()
    assert (repo.parent / "skip.txt").read_text() == ""
    out = repo.parent / "fresh-begin.json"
    assert _helper(repo, "run-begin", "--out", str(out), "--base-branch", "base",
                   env=env).returncode == 0
    assert not out.exists(), "run-begin writes no state it could not read"


def test_a_file_whose_name_is_not_plain_ascii_is_seen(repo: Path) -> None:
    """git quotes such a name unless asked not to, and the quoted spelling is
    no path: the edit read as a file that is not there, on both sides."""
    odd = f"{_SRC}/mödule.py"
    (repo / odd).write_text("M = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "an odd name")
    row = _record(repo)
    (repo / odd).write_text("M = 2\n")
    said, skip, _plan_ = _plan(repo)
    begun = json.loads((repo.parent / "begin.json").read_text())
    assert begun["differing"][odd].startswith("100644 ")
    assert skip == [] and f"{odd} differs and is not a test file" in said, row["at"]


def test_the_plan_writes_what_the_run_starts_on(repo: Path) -> None:
    """One reading of the tree serves the plan and the run's record."""
    _record(repo)
    _edit(repo, _A)
    _plan(repo)
    begun = json.loads((repo.parent / "begin.json").read_text())
    assert _A in begun["differing"] and begun["root"] == str(repo)
    assert begun["head"] == _git(repo, "rev-parse", "HEAD")


# ── a run that skipped ───────────────────────────────────────────────────────

def test_a_run_that_skipped_passes_the_skipped_files_on(repo: Path) -> None:
    """Its record names them and keeps their lines, so the run after it can
    skip them again without the first record."""
    first = _record(repo)
    _edit(repo, _A)
    _said, skip, _plan_ = _plan(repo)
    assert skip == [_B]
    fresh = {"": {_HUB: [1]}, f"{_A}::test_a|run": {_HUB: [10]},
             f"{_C}::test_c|setup": {_HUB: [30, 31]}}
    second = _record(repo, contexts=fresh, ran=(_A, _C), planned=True)
    assert second["skipped"] == {"files": [_B], "state": first["state"], "at": first["at"]}
    assert _kept(repo, second["kept"]) == {
        "by_test": {_HUB: {_A: [[10, 10]], _B: [[20, 20]], _C: [[30, 31]]},
                    _LEAF: {_B: [[5, 5]]}},
        "at_import": {_HUB: [[1, 2]], _LEAF: [[1, 1]]},
        "gated": [_HUB, _LEAF], "measured": [_HUB, _LEAF], "shared": {}, "users": {},
    }
    (repo.parent / "logs" / "runs.d" / f"{first['kept']}.kept.json.gz").unlink()
    said, skip, _plan_ = _plan(repo)
    assert skip == [_A, _B, _C], said


def test_a_plan_made_for_another_tree_is_not_passed_on(repo: Path) -> None:
    """The record's tree is the one the run started on. A plan that names
    another state is not this run's, and the record keeps nothing."""
    _record(repo)
    _plan(repo)
    plan = repo.parent / "plan.json"
    plan.write_text(json.dumps({**json.loads(plan.read_text()), "state": "another"}))
    row = _record(repo, planned=True)
    assert row["kept"] is None and row["skipped"] is None


# ── the coverage data the gate reads after a skip ────────────────────────────

def _lines(db: Path, repo: Path, rel: str) -> list[int]:
    data = coverage.CoverageData(basename=str(db))
    data.read()
    return sorted(data.lines(str(repo / rel)) or [])


def test_the_merged_copy_holds_this_runs_lines_and_the_skipped_files(repo: Path) -> None:
    _record(repo)
    _edit(repo, _A)
    _plan(repo)
    fresh = _coverage_db(repo, {"": {_HUB: [1]}, f"{_A}::test_a|run": {_HUB: [10, 12]}}, "fresh.db")
    out = repo.parent / "merged.db"
    done = _helper(repo, "pass-merge", "--coverage-db", str(fresh),
                   "--plan", str(repo.parent / "plan.json"), "--out", str(out))
    assert done.returncode == 0, done.stderr
    assert _lines(out, repo, _HUB) == [1, 2, 10, 12, 20]
    assert _lines(out, repo, _LEAF) == [1, 5]
    assert _lines(fresh, repo, _HUB) == [1, 10, 12], "the run's own data is as measured"
    assert _lines(fresh, repo, _LEAF) == []


def test_a_file_the_record_measured_stays_in_the_gates_report(repo: Path) -> None:
    """leaf.py was imported in the recorded run and no test ran a line of it,
    so nothing is carried for it. Left out of the data, the report would not
    list it and it could not fail the gate; a whole run lists it."""
    contexts = {"": {_HUB: [1, 2], _LEAF: [1]}, f"{_A}::test_a|run": {_HUB: [10]},
                f"{_B}::test_b|run": {_HUB: [20]}, f"{_C}::test_c|run": {_HUB: [30]}}
    _record(repo, contexts=contexts)
    _said, skip, plan = _plan(repo)
    assert skip == [_A, _B, _C] and plan is not None
    assert _LEAF not in plan["carried"] and _LEAF in plan["measured"]
    out = repo.parent / "merged.db"
    done = _helper(repo, "pass-merge", "--plan", str(repo.parent / "plan.json"), "--out", str(out))
    assert done.returncode == 0, done.stderr
    data = coverage.CoverageData(basename=str(out))
    data.read()
    assert str(repo / _LEAF) in data.measured_files()
    assert _lines(out, repo, _LEAF) == []
    report = subprocess.run(
        [sys.executable, "-m", "coverage", "report", f"--include={_LEAF}", "--fail-under=100"],
        cwd=str(repo), capture_output=True, text=True,
        env={**__import__("os").environ, "COVERAGE_FILE": str(out)})
    assert report.returncode == 2, report.stdout + report.stderr
    assert "No data to report" not in report.stdout + report.stderr


def test_a_merge_that_cannot_be_made_fails_and_leaves_no_copy(repo: Path) -> None:
    """Every other command of the helper exits 0 on failure. This one is
    gated on: a copy that is missing or half made reads as "no data"."""
    out = repo.parent / "merged.db"
    out.write_text("left by an earlier run")
    done = _helper(repo, "pass-merge", "--plan", str(repo.parent / "no-plan.json"),
                   "--out", str(out))
    assert done.returncode == 1 and "pass-merge failed" in done.stderr
    assert not out.exists()
    _record(repo)
    _plan(repo)
    broken = repo.parent / "broken.db"
    broken.write_text("not a coverage database")
    done = _helper(repo, "pass-merge", "--coverage-db", str(broken),
                   "--plan", str(repo.parent / "plan.json"), "--out", str(out))
    assert done.returncode == 1 and not out.exists()


def test_with_no_run_at_all_the_copy_holds_the_skipped_files_lines(repo: Path) -> None:
    """Every file was skipped, so pytest never ran and left no data."""
    _record(repo)
    _plan(repo)
    out = repo.parent / "merged.db"
    out.write_text("left by an earlier run")
    done = _helper(repo, "pass-merge", "--coverage-db", str(repo.parent / "absent.db"),
                   "--plan", str(repo.parent / "plan.json"), "--out", str(out))
    assert done.returncode == 0, done.stderr
    assert _lines(out, repo, _HUB) == [1, 2, 10, 11, 20, 30]
    assert _lines(out, repo, _LEAF) == [1, 5]
