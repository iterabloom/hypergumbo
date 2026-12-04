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


def _helper(repo: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    logs = repo.parent / "logs"
    return subprocess.run(
        [sys.executable, str(_HELPER), "--repo-root", str(repo),
         "--index", str(logs / "index.sqlite"), "--runs", str(logs / "runs.jsonl"),
         "--stale-log", str(logs / "stale.jsonl"), *argv],
        capture_output=True, text=True, cwd=str(repo))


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
    (root / _LEAF).write_text("L = 2\n" * 10)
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


def _gated(repo: Path) -> Path:
    listing = repo.parent / "gated.txt"
    listing.write_text(f"{_HUB}\n{_LEAF}\n")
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
    }, "no shared-fixture context, and each line under the file whose test ran it"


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
