# SPDX-License-Identifier: AGPL-3.0-or-later
"""The cycle log: one append-only row per merged PR and per local test run.

What is pinned, against a real git history, a real auto-pr ledger and real
run records:

* a merge row's numbers: first commit to merge, auto-pr to merge, CI
  failures since the previous merge, local runs and tests and seconds in the
  window since the previous merge, lines added and deleted, the manifest's
  share of them;
* the PR's commits stop at the previous merge, at a tracker commit and at the
  manifest's baseline;
* unknown is null, never 0: the first merge has no window, a window that
  begins before the first run record has no local numbers, a run with no
  stored duration is counted but not timed;
* collecting twice appends nothing; a later merge appends only itself;
* the report compares the last day and week against the 28 days before.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from hypergumbo_core import cycle_log
from hypergumbo_core.cycle_log import collect, main, read_rows_since, render, report


def _git(repo: Path, *argv: str, date: str | None = None) -> str:
    env = dict(os.environ)
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",  # noqa: S607
         "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *argv],
        capture_output=True, text=True, check=True, env=env)
    return done.stdout.strip()


def _commit(repo: Path, message: str, date: str, files: dict[str, str]) -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", message, date=date)
    return _git(repo, "rev-parse", "HEAD")


def _jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def _rows(path: Path) -> list[dict]:
    return [json.loads(ln) for ln in path.read_text().splitlines()]


@pytest.fixture
def world(tmp_path: Path) -> dict:
    """Two merged PRs with a tracker sync between them.

    PR 1: ``feat: a`` (3 lines) and its manifest, whose baseline is ``init``.
    Then a tracker commit, which no ledger row merged. PR 2: ``fix: b`` (one
    line added in b.py, one deleted from a.py) and its manifest.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    init = _commit(repo, "init", "2026-11-30T08:00:00+00:00", {"README": "x\n"})
    _commit(repo, "feat: a", "2026-11-30T10:00:00+00:00", {"a.py": "1\n2\n3\n"})
    pr1 = _commit(repo, "ci: test manifest for a", "2026-11-30T10:05:00+00:00",
                  {".ci/affected-tests.txt": f"# Baseline: {init}\nt.py\n"})
    tracker = _commit(repo, "tracker: 1 file", "2026-11-30T10:40:00+00:00",
                      {".agent/tracker/.ops/x.ops": "op\n"})
    _commit(repo, "fix: b", "2026-11-30T11:00:00+00:00",
            {"a.py": "1\n2\n", "b.py": "b\n"})
    pr2 = _commit(repo, "ci: test manifest for b", "2026-11-30T11:05:00+00:00",
                  {".ci/affected-tests.txt": f"# Baseline: {tracker}\nt.py\nu.py\n"})
    ledger = tmp_path / "AUTOPR_HISTORY.jsonl"
    _jsonl(ledger, [
        {"timestamp": "2026-11-30T10:20:00Z", "final_state": "detached_watching",
         "pr_number": None, "merged_sha": None},
        {"timestamp": "2026-11-30T10:30:00Z", "final_state": "merged",
         "pr_number": 1, "merged_sha": pr1},
        {"timestamp": "2026-11-30T11:10:00Z", "final_state": "ci_failed",
         "pr_number": 2, "merged_sha": None},
        {"timestamp": "2026-11-30T11:40:00Z", "final_state": "detached_watching",
         "pr_number": None, "merged_sha": None},
        {"timestamp": "2026-11-30T12:00:00Z", "final_state": "merged",
         "pr_number": 2, "merged_sha": pr2},
    ])
    runs = tmp_path / "run_records.jsonl"
    _jsonl(runs, [
        {"at": "2026-11-30T09:50:00+00:00", "kind": "selected", "tests_ran": 100,
         "exit": 0, "wall_s": 20.0, "tests_s": 15.0, "branch": "a"},
        {"at": "2026-11-30T10:45:00+00:00", "kind": "explicit", "tests_ran": 10,
         "exit": 1, "wall_s": 5.0, "tests_s": 3.0, "branch": "b"},
        # A record with no duration (an older one): counted, not timed.
        {"at": "2026-11-30T11:20:00+00:00", "kind": "explicit", "tests_ran": 10, "exit": 0},
        {"at": "2026-11-30T11:50:00+00:00", "kind": "selected", "tests_ran": 20,
         "exit": 0, "wall_s": 7.0, "tests_s": 6.0, "branch": "b"},
        {"at": "2026-11-30T12:30:00+00:00", "kind": "selected", "tests_ran": 5,
         "exit": 0, "wall_s": 2.0, "tests_s": 1.0, "branch": "c"},
    ])
    return {"repo": repo, "ledger": ledger, "runs": runs, "log": tmp_path / "cycle_log.jsonl",
            "init": init, "pr1": pr1, "tracker": tracker, "pr2": pr2}


def _collect(w: dict) -> int:
    return collect(repo=w["repo"], ledger=w["ledger"], runs=w["runs"], log=w["log"])


def _merges(w: dict) -> dict[int, dict]:
    return {r["pr"]: r for r in _rows(w["log"]) if r["row"] == "merge"}


def test_a_merge_row_holds_the_cycle_of_its_pr(world: dict) -> None:
    _collect(world)
    pr2 = _merges(world)[2]
    assert pr2["merged_at"] == "2026-11-30T12:00:00Z"
    assert pr2["merged_sha"] == world["pr2"]
    assert pr2["kind"] == "feature"
    assert pr2["first_commit_to_merge_min"] == 60.0, "fix: b was authored at 11:00"
    assert pr2["autopr_to_merge_min"] == 20.0, "the auto-pr run began at 11:40"
    assert pr2["ci_failed_since_previous_merge"] == 1
    assert pr2["window_start"] == "2026-11-30T10:30:00Z"
    assert pr2["since_previous_merge_min"] == 90.0
    assert pr2["local_runs"] == 3, "10:45, 11:20 and 11:50; not 09:50 nor 12:30"
    assert pr2["local_tests_ran"] == 40, "each run's tests count once per run"
    assert pr2["local_runs_timed"] == 2
    assert pr2["local_test_seconds"] == 12.0, "only the two runs with a stored duration"
    assert pr2["commits"] == 2, "fix: b and its manifest; the tracker commit is not the PR's"
    assert pr2["base"] == world["tracker"]
    assert (pr2["lines_added"], pr2["lines_deleted"], pr2["files_changed"]) == (3, 2, 3)
    assert pr2["manifest_lines"] == 3, "the baseline line replaced, u.py added"


def test_the_first_merge_has_no_window_and_its_pr_stops_at_the_baseline(world: dict) -> None:
    _collect(world)
    pr1 = _merges(world)[1]
    assert pr1["window_start"] is None and pr1["since_previous_merge_min"] is None
    assert pr1["local_runs"] is None and pr1["local_tests_ran"] is None
    assert pr1["local_test_seconds"] is None, "unknown is null, not 0"
    assert pr1["ci_failed_since_previous_merge"] is None
    assert pr1["base"] == world["init"], "the manifest's baseline"
    assert pr1["commits"] == 2
    assert (pr1["lines_added"], pr1["lines_deleted"]) == (5, 0)
    assert pr1["manifest_lines"] == 2
    assert pr1["autopr_to_merge_min"] == 10.0


def test_a_window_that_begins_before_the_first_run_record_has_no_local_numbers(
        world: dict) -> None:
    rows = _rows(world["runs"])
    _jsonl(world["runs"], [r for r in rows if r["at"] >= "2026-11-30T11:00"])
    _collect(world)
    pr2 = _merges(world)[2]
    assert pr2["local_runs"] is None and pr2["local_tests_ran"] is None
    assert pr2["local_test_seconds"] is None


def test_a_tracker_pr_is_its_tracker_commits(world: dict) -> None:
    rows = _rows(world["ledger"])
    rows.insert(2, {"timestamp": "2026-11-30T10:41:00Z", "final_state": "merged",
                    "pr_number": 9, "merged_sha": world["tracker"]})
    _jsonl(world["ledger"], rows)
    _collect(world)
    merges = _merges(world)
    assert merges[9]["kind"] == "tracker"
    assert merges[9]["base"] == world["pr1"] and merges[9]["commits"] == 1
    assert merges[2]["base"] == world["tracker"], "stops at the previous merge too"


def test_a_merge_whose_commit_is_not_here_has_no_git_numbers(world: dict) -> None:
    rows = _rows(world["ledger"])
    rows.append({"timestamp": "2026-11-30T13:00:00Z", "final_state": "merged",
                 "pr_number": 3, "merged_sha": "f" * 40})
    rows.append({"timestamp": "2026-11-30T13:10:00Z", "final_state": "merged",
                 "pr_number": None, "merged_sha": None})
    _jsonl(world["ledger"], rows)
    _collect(world)
    pr3 = _merges(world)[3]
    assert pr3["commits"] is None and pr3["lines_added"] is None and pr3["kind"] is None
    assert pr3["first_commit_to_merge_min"] is None
    assert pr3["autopr_to_merge_min"] is None, "no auto-pr run began after the last merge"
    assert pr3["local_runs"] == 1, "the 12:30 run"
    keyless = [r for r in _rows(world["log"]) if r["row"] == "merge" and r["pr"] is None]
    assert len(keyless) == 1 and keyless[0]["merged_at"] == "2026-11-30T13:10:00Z"


def test_a_walk_that_finds_no_stop_has_no_base(world: dict, monkeypatch) -> None:
    monkeypatch.setattr(cycle_log, "MAX_PR_COMMITS", 1)
    _collect(world)
    pr1 = _merges(world)[1]
    assert pr1["base"] is None and pr1["commits"] is None and pr1["lines_added"] is None
    assert pr1["first_commit_to_merge_min"] is None


def test_each_run_record_becomes_one_slim_run_row(world: dict) -> None:
    _collect(world)
    runs = [r for r in _rows(world["log"]) if r["row"] == "run"]
    assert [r["at"] for r in runs] == [
        "2026-11-30T09:50:00+00:00", "2026-11-30T10:45:00+00:00", "2026-11-30T11:20:00+00:00",
        "2026-11-30T11:50:00+00:00", "2026-11-30T12:30:00+00:00"]
    assert runs[1] == {"row": "run", "at": "2026-11-30T10:45:00+00:00", "kind": "explicit",
                       "tests_ran": 10, "exit": 1, "wall_s": 5.0, "tests_s": 3.0,
                       "branch": "b"}
    assert runs[2]["wall_s"] is None and runs[2]["branch"] is None


def test_collecting_twice_appends_nothing_and_a_later_merge_appends_only_itself(
        world: dict) -> None:
    assert _collect(world) == 7
    before = world["log"].read_text()
    assert _collect(world) == 0
    assert world["log"].read_text() == before
    _commit(world["repo"], "feat: c", "2026-11-30T12:40:00+00:00", {"c.py": "c\n"})
    pr3 = _commit(world["repo"], "ci: test manifest for c", "2026-11-30T12:41:00+00:00",
                  {".ci/affected-tests.txt": "# Baseline: x\nt.py\n"})
    with world["ledger"].open("a") as fh:
        fh.write(json.dumps({"timestamp": "2026-11-30T12:50:00Z", "final_state": "merged",
                             "pr_number": 3, "merged_sha": pr3}) + "\n")
    with world["runs"].open("a") as fh:
        fh.write(json.dumps({"at": "2026-11-30T12:45:00+00:00", "kind": "selected",
                             "tests_ran": 1, "exit": 0, "wall_s": 1.0, "tests_s": 1.0,
                             "branch": "c"}) + "\n")
    assert _collect(world) == 2
    assert world["log"].read_text().startswith(before), "append-only"
    pr3_row = _merges(world)[3]
    assert pr3_row["base"] == world["pr2"] and pr3_row["local_runs"] == 2


def test_missing_inputs_collect_nothing(tmp_path: Path) -> None:
    assert collect(repo=tmp_path, ledger=tmp_path / "no-ledger", runs=tmp_path / "no-runs",
                   log=tmp_path / "out" / "log.jsonl") == 0
    assert (tmp_path / "out" / "log.jsonl").read_text() == ""


def test_rows_are_read_back_from_the_end_without_the_older_ones(tmp_path: Path) -> None:
    path = tmp_path / "runs.jsonl"
    rows = [{"at": f"2026-11-30T{h:02d}:00:00+00:00", "n": h} for h in range(24)]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n\n")
    since = datetime(2026, 11, 30, 20, tzinfo=timezone.utc)
    got = read_rows_since(path, since, block=64)
    assert [r["n"] for r in got] == [21, 22, 23]
    assert read_rows_since(path, None, block=64)[0]["n"] == 0
    assert read_rows_since(tmp_path / "absent", since) == []


def test_what_cannot_be_read_is_null(tmp_path: Path, world: dict) -> None:
    assert cycle_log._parse("not a time") is None and cycle_log._parse(None) is None
    assert cycle_log._parse("2026-11-30T10:00:00").tzinfo is not None, "naive is UTC"
    assert cycle_log._minutes(None, datetime.now(timezone.utc)) is None
    path = tmp_path / "runs.jsonl"
    path.write_text('torn{\n["a list"]\n{"at": "2026-11-30T10:00:00+00:00"}\n')
    assert cycle_log._first_time(path) == datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
    path.write_text("torn{\n")
    assert cycle_log._first_time(path) is None
    assert cycle_log._first_time(tmp_path / "absent") is None
    assert cycle_log._baseline(world["repo"], world["init"]) is None, "no manifest there"
    assert cycle_log._lines_changed({"lines_added": 1, "lines_deleted": None}) is None


# ── the report ───────────────────────────────────────────────────────────────

def _merge_row(at: str, *, cycle: float, tests: int, kind: str = "feature") -> dict:
    return {"row": "merge", "pr": None, "merged_at": at, "kind": kind,
            "first_commit_to_merge_min": cycle, "autopr_to_merge_min": cycle / 4,
            "local_tests_ran": tests, "local_test_seconds": tests / 100,
            "lines_added": 10, "lines_deleted": 5, "manifest_lines": 3}


def test_the_report_compares_the_last_day_and_week_with_the_28_days_before() -> None:
    now = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    rows = [_merge_row(f"2026-11-{d:02d}T10:00:00Z", cycle=30.0, tests=1000)
            for d in range(1, 23)]
    rows += [_merge_row(f"2026-11-{d:02d}T10:00:00Z", cycle=60.0, tests=1000)
             for d in (24, 26, 28)]
    rows.append(_merge_row("2026-11-30T09:00:00Z", cycle=90.0, tests=1000))
    rows.append(_merge_row("2026-11-30T09:30:00Z", cycle=1.0, tests=1, kind="tracker"))
    rows.append({"row": "run", "at": "2026-11-30T08:00:00+00:00", "wall_s": 30.0})
    rows.append({"row": "run", "at": "2026-11-10T08:00:00+00:00", "wall_s": 10.0})
    rows.append({"row": "run", "at": "2026-11-10T09:00:00+00:00", "wall_s": None})
    got = report(rows, now=now)
    cycle = got["first_commit_to_merge_min"]
    assert cycle["last_24h"] == 90.0 and cycle["last_7d"] == 60.0 and cycle["baseline"] == 30.0
    assert cycle["flag_7d"] == "up" and cycle["flag_24h"] == "up"
    assert got["merges_per_day"]["last_7d"] == pytest.approx(4 / 7)
    assert got["merges_per_day"]["baseline"] == pytest.approx(22 / 28)
    assert got["merges_per_day"]["flag_7d"] is None, "a 0.73x change is inside the band"
    assert got["local_tests_ran_per_merge"]["flag_7d"] is None
    assert got["lines_changed_per_merge"]["last_7d"] == 12, "added + deleted - manifest"
    assert got["local_run_wall_s"]["last_24h"] == 30.0
    assert got["local_run_wall_s"]["baseline"] == 10.0
    assert got["since_previous_merge_min"]["last_7d"] is None, "the rows here have none"
    text = render(got, now=now)
    assert "first commit -> merge (min)" in text and "UP" in text


def test_an_empty_window_is_a_dash_not_a_zero() -> None:
    now = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    got = report([], now=now)
    assert got["first_commit_to_merge_min"] == {
        "last_24h": None, "last_7d": None, "baseline": None, "flag_24h": None, "flag_7d": None}
    assert got["merges_per_day"]["last_7d"] == 0.0
    assert got["merges_per_day"]["flag_7d"] is None, "no baseline, no ratio"
    assert "—" in render(got, now=now)


def test_a_drop_is_flagged_down() -> None:
    now = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    rows = [_merge_row(f"2026-11-{d:02d}T10:00:00Z", cycle=30.0, tests=1000)
            for d in range(1, 23)]
    rows.append(_merge_row("2026-11-29T10:00:00Z", cycle=30.0, tests=10))
    got = report(rows, now=now)
    assert got["local_tests_ran_per_merge"]["flag_7d"] == "down"
    assert got["merges_per_day"]["flag_7d"] == "down"


# ── the command ──────────────────────────────────────────────────────────────

def test_the_command_collects_then_reports(world: dict, capsys) -> None:
    args = ["--repo-root", str(world["repo"]), "--ledger", str(world["ledger"]),
            "--runs", str(world["runs"]), "--log", str(world["log"])]
    assert main([*args, "collect"]) == 0
    assert "7 merge and run row(s), 0 item row(s) appended" in capsys.readouterr().out
    assert main([*args, "collect", "--quiet"]) == 0
    assert capsys.readouterr().out == ""
    assert main([*args, "report", "--now", "2026-11-30T13:00:00Z"]) == 0
    out = capsys.readouterr().out
    assert "first commit -> merge (min)" in out
    assert main([*args, "report", "--json", "--now", "2026-11-30T13:00:00Z"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["first_commit_to_merge_min"]["last_24h"] == 45.0, "the median of 30 and 60"


def test_the_command_finds_the_ledger_in_the_repositorys_git_dir(
        world: dict, capsys, monkeypatch) -> None:
    git_dir = world["repo"] / ".git"
    (git_dir / "AUTOPR_HISTORY.jsonl").write_text(world["ledger"].read_text())
    monkeypatch.setenv("HG_RUN_RECORDS", str(world["runs"]))
    monkeypatch.setenv("HG_CYCLE_LOG", str(world["log"]))
    assert main(["--repo-root", str(world["repo"]), "collect"]) == 0
    assert len(_merges(world)) == 2
    assert main(["--repo-root", str(world["repo"]), "report"]) == 0
