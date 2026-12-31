# SPDX-License-Identifier: AGPL-3.0-or-later
"""At session start, how far GitHub is behind the repository a checkout merges into.

In a checkout whose ``origin`` is not GitHub's and which names GitHub with a
remote called ``github``, a merge lands at origin first and a job there
publishes it to GitHub afterwards, writing how each run ended at
``refs/sync/status``. ``sync_status_nudge.py`` fetches that one ref and turns
it into one line, or into nothing: what waits for a person is always said, a
lag only past a threshold, and a record too old to be a running job's is a
warning of its own.

The rules are tested on records built here (:func:`record`), and the fields
those records use are held to the ones the real job writes: one test has
``hglab.sync.publish_status`` write a record into a throwaway repository and
reads it back through the nudge. The last tests run the script, and the hook's
shell that calls it, as subprocesses in a bare environment.
"""
# covers: .agent/hooks/_shared/sync_status_nudge.py, .agent/hooks/_shared/session_start_logic.sh
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from _homelab_harness import make_lab

REPO_ROOT = Path(__file__).resolve().parents[1]
NUDGE_PATH = REPO_ROOT / ".agent" / "hooks" / "_shared" / "sync_status_nudge.py"
SESSION_START_LOGIC = REPO_ROOT / ".agent" / "hooks" / "_shared" / "session_start_logic.sh"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
}
NOW = 1_800_000_000.0
MINUTE, HOUR = 60.0, 3600.0
TIP = "a" * 40


def _load() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("sync_status_nudge", str(NUDGE_PATH))
    spec = importlib.util.spec_from_loader("sync_status_nudge", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["sync_status_nudge"] = module
    loader.exec_module(module)
    return module


nudge = _load()


OTHER = "b" * 40


def record(state: str = "in-sync", *, ahead: int | None = 0, level: float | None = 5 * MINUTE,
           age: float = 2 * MINUTE, reachable: bool = True, same: bool | None = None,
           **more: Any) -> dict[str, Any]:
    """A record as the job writes it: ended ``state`` ``age`` seconds ago, the trunks
    last level ``level`` seconds ago. The two trunks are the same commit after an ending
    that says so, and two different commits otherwise, unless ``same`` says."""
    if same is None:
        same = state in ("in-sync", "brought-home", "published")
    return {
        "run": 7, "at": NOW - age, "ended_at": NOW - age, "state": state,
        "detail": more.pop("detail", f"the {state} sentence"),
        "trunk": "dev", "here": TIP, "github": TIP if same else OTHER, "ahead": ahead,
        "github_reachable": reachable,
        "last_success_at": None if level is None else NOW - level,
        "blocked": None, "owed": {}, "side": None, "drop": [], "requeued": [], "stranded": [],
        "told": [], **more,
    }


def line(rec: dict[str, Any] | None, *, refreshed: bool = True) -> str:
    said: str = nudge.compute_line(rec, now=NOW, refreshed=refreshed)
    return said


# ── nothing to say ──────────────────────────────────────────────────────────

class TestTheUsualCaseIsSilence:
    @pytest.mark.parametrize("state", ["in-sync", "brought-home", "published"])
    def test_level_trunks(self, state: str) -> None:
        assert line(record(state)) == ""

    def test_an_ending_that_says_level_is_believed(self) -> None:
        """The job sets the time of the last level run in the same breath as such an
        ending. A record that disagrees with itself there is not a lag."""
        assert line(record("in-sync", level=2 * HOUR)) == ""
        assert line(record("in-sync", level=2 * HOUR, same=False)) == ""

    def test_a_few_commits_ahead_for_a_few_minutes(self) -> None:
        """What a job that runs every five minutes looks like between two runs."""
        assert line(record("retry", ahead=3, level=10 * MINUTE)) == ""

    def test_just_under_both_thresholds(self) -> None:
        assert line(record("error", ahead=19, level=59 * MINUTE)) == ""

    def test_github_unreachable_for_a_while_with_nothing_to_publish(self) -> None:
        assert line(record("unreachable", ahead=0, level=3 * HOUR, reachable=False)) == ""

    @pytest.mark.parametrize("state", ["requeued", "stranded", "reset"])
    def test_after_both_trunks_moved_they_are_one_commit_and_that_is_no_lag(self, state: str) -> None:
        """The job SET origin's trunk to GitHub's. Its ending is not one of the level
        ones and does not move the time of the last level run, so the record is read
        by its two commits: the same, an hour after the last "success"."""
        assert line(record(state, ahead=0, level=3 * HOUR, same=True)) == ""

    @pytest.mark.parametrize("state", ["requeued", "stranded", "reset"])
    def test_those_endings_are_not_level_by_their_name(self, state: str) -> None:
        assert "WARNING" in line(record(state, ahead=2, level=3 * HOUR, same=False))


# ── the lag ─────────────────────────────────────────────────────────────────

class TestTheLagWhileGitHubIsReachable:
    def test_not_level_for_an_hour_is_a_warning_with_the_job_s_last_ending(self) -> None:
        said = line(record("error", ahead=2, level=60 * MINUTE, detail="the fetch failed"))
        assert said == ("Sync with GitHub: WARNING: origin's dev is 2 commit(s) ahead of GitHub's; "
                        "the two were last level 60 min ago (the job's last ending: error: the fetch failed)")

    def test_twenty_commits_ahead_is_a_warning_however_recent(self) -> None:
        said = line(record("retry", ahead=20, level=4 * MINUTE))
        assert "WARNING: origin's dev is 20 commit(s) ahead of GitHub's" in said

    def test_an_hour_of_failures_with_nothing_ahead_is_still_a_warning(self) -> None:
        """Credentials that stopped working: nothing is ahead as far as origin knows,
        and nothing GitHub merges is coming home either."""
        said = line(record("error", ahead=0, level=90 * MINUTE, detail="GitHub would not have this machine"))
        assert "WARNING" in said and "holds nothing GitHub's lacks, as far as origin knows" in said
        assert "GitHub would not have this machine" in said

    def test_a_long_detail_is_cut(self) -> None:
        said = line(record("error", ahead=1, level=2 * HOUR, detail="word " * 200))
        assert len(said) < 500 and "…" in said


class TestAJobThatHasNeverSucceeded:
    """There is no lag to measure from, which is not the same as nothing to say: these
    are the records the real job writes on a machine GitHub refuses or cannot be reached
    from, from its first run on."""

    def test_refused_from_the_first_run(self) -> None:
        said = line(record("error", ahead=None, level=None, detail="GitHub would not have this machine"))
        assert said == ("Sync with GitHub: WARNING: the job has never brought the two level; how far "
                        "apart the two are is not recorded (the job's last ending: error: "
                        "GitHub would not have this machine)")

    def test_unreachable_from_the_first_run(self) -> None:
        said = line(record("unreachable", ahead=None, level=None, reachable=False))
        assert "WARNING: the job has never brought the two level" in said and "unreachable" in said

    def test_a_first_run_that_found_them_level_is_silent(self) -> None:
        assert line(record("in-sync", level=0)) == ""


class TestTheLagWhileGitHubIsNotReachable:
    def test_something_ahead_is_one_plain_line(self) -> None:
        said = line(record("unreachable", ahead=4, level=3 * HOUR, reachable=False))
        assert said == ("Sync with GitHub: GitHub is not reachable from origin; origin's dev is "
                        "4 commit(s) ahead of GitHub's; the two were last level 3 h ago")
        assert "WARNING" not in said

    def test_twelve_hours_is_a_warning(self) -> None:
        said = line(record("unreachable", ahead=4, level=12 * HOUR, reachable=False))
        assert "WARNING: GitHub is not reachable from origin" in said and "12 h ago" in said

    def test_twelve_hours_with_nothing_ahead_is_a_warning_too(self) -> None:
        """Nothing GitHub merged in that time has come home, and no scheduled verdict."""
        said = line(record("unreachable", ahead=0, level=30 * HOUR, reachable=False))
        assert "WARNING" in said and "30 h ago" in said

    def test_days_are_said_in_days(self) -> None:
        assert "3 days ago" in line(record("unreachable", ahead=1, level=80 * HOUR, reachable=False))

    def test_it_is_said_beside_a_block_too(self) -> None:
        """The block says nothing is published; it does not say that nothing GitHub
        merged is coming home either."""
        blocked = {"check": "scip-java", "tip": TIP, "since": NOW - 20 * HOUR}
        said = line(record("unreachable", ahead=3, level=20 * HOUR, reachable=False, blocked=blocked))
        assert "sync BLOCKED: scip-java" in said
        assert "WARNING: GitHub is not reachable from origin" in said


# ── what waits for somebody is always said ──────────────────────────────────

class TestWhatWaitsForSomebody:
    def test_a_red_check_before_publishing(self) -> None:
        blocked = {"check": "scip-java", "tip": "0123456789abcdef" * 2 + "01234567", "since": NOW - 3 * HOUR}
        said = line(record("blocked", ahead=1, level=10 * MINUTE, blocked=blocked))
        assert said == ("Sync with GitHub: sync BLOCKED: scip-java red at 01234567 for 3 h: "
                        "nothing merged at origin since is on GitHub")

    def test_a_block_that_has_lasted_is_not_said_twice_as_a_lag(self) -> None:
        blocked = {"check": "scip-java", "tip": TIP, "since": NOW - 5 * HOUR}
        said = line(record("blocked", ahead=30, level=5 * HOUR, blocked=blocked))
        assert said.count("BLOCKED") == 1 and "WARNING" not in said

    @pytest.mark.parametrize("state", ["disputed", "fallback", "push-refused"])
    def test_each_ending_that_did_not_publish_is_said_with_its_sentence(self, state: str) -> None:
        said = line(record(state, ahead=1, level=10 * MINUTE))
        assert said == f"Sync with GitHub: sync {state}: the {state} sentence"

    def test_the_sentence_of_such_an_ending_is_not_cut_before_its_pull_request(self) -> None:
        """The job's sentence for a change waiting on a pull request ends with the
        number; cut where an error's detail is cut, the number was gone."""
        sentence = ("the note of 0123456789ab does not match what is there: " + "words " * 40
                    + "pull request #4711 carries it")
        assert len(sentence) > 250
        assert "pull request #4711 carries it" in line(record("fallback", ahead=1, detail=sentence))

    def test_one_of_those_that_has_lasted_gets_the_lag_warning_as_well(self) -> None:
        said = line(record("fallback", ahead=2, level=2 * HOUR))
        assert "sync fallback: the fallback sentence" in said and "WARNING: origin's dev is 2" in said
        assert "the job's last ending" not in said, "its sentence is in the line already"

    def test_a_requeued_branch_that_is_not_merged(self) -> None:
        said = line(record(requeued=[{"branch": "sync-requeue/0123456789ab", "state": "red"}]))
        assert said == "Sync with GitHub: re-queued and not merged: sync-requeue/0123456789ab (red)"

    def test_a_kept_tip_is_counted_as_a_tip_not_as_a_commit(self) -> None:
        """One kept tip can stand for several commits; the record does not say how many."""
        said = line(record(stranded=[f"refs/sync/stranded/{TIP}"]))
        assert said == ("Sync with GitHub: 1 kept tip(s), of commits merged at origin once and not "
                        f"in dev now: refs/sync/stranded/{TIP}")

    def test_what_a_run_said_once(self) -> None:
        said = line(record(told=["recording was owed since a waiver and the settings no longer name it"]))
        assert "the sync job says: recording was owed since a waiver" in said


# ── a record that is old, missing or unreadable ─────────────────────────────

class TestTheRecordItself:
    def test_one_older_than_fifteen_minutes_is_a_job_that_is_not_running_or_is_slow(self) -> None:
        said = line(record("in-sync", age=16 * MINUTE))
        assert said == ("Sync with GitHub: WARNING: the sync job's last record is 16 min old (it ended "
                        "in-sync): the job is not running, or one run of it is taking that long")

    def test_fifteen_minutes_is_not_yet_old(self) -> None:
        assert line(record("in-sync", age=15 * MINUTE)) == ""

    def test_its_age_is_counted_from_when_the_run_ended(self) -> None:
        """A run that took eight minutes writes a record whose start is eight minutes
        back already. Counted from the start, two such runs in a row read as a job
        that had stopped."""
        slow = record("in-sync") | {"at": NOW - 20 * MINUTE, "ended_at": NOW - 4 * MINUTE}
        assert line(slow) == ""
        stopped = record("in-sync") | {"at": NOW - 40 * MINUTE, "ended_at": NOW - 20 * MINUTE}
        assert "last record is 20 min old" in line(stopped)

    def test_a_record_with_no_end_time_is_counted_from_its_start(self) -> None:
        older = record("in-sync", age=16 * MINUTE)
        del older["ended_at"]
        assert "last record is 16 min old" in line(older)

    def test_an_old_copy_is_not_a_stopped_job_when_origin_did_not_answer(self) -> None:
        """An old copy is then all there is: it says nothing of whether the job runs."""
        assert line(record("in-sync", age=3 * HOUR), refreshed=False) == ""

    def test_what_an_old_copy_does_say_is_marked_as_not_refreshed(self) -> None:
        said = line(record("push-refused", ahead=1, age=3 * HOUR), refreshed=False)
        assert "sync push-refused" in said
        assert said.endswith("as of the copy already here, which could not be refreshed (3 h old)")

    def test_an_old_copy_s_lag_is_measured_to_when_it_was_written(self) -> None:
        """Written 13 hours ago, five minutes after the trunks were last level: that is
        a lag of five minutes then, and nothing is known of now."""
        old = record("error", ahead=2, age=13 * HOUR, level=13 * HOUR + 5 * MINUTE)
        assert line(old, refreshed=False) == ""
        lagging = record("error", ahead=2, age=13 * HOUR, level=15 * HOUR)
        said = line(lagging, refreshed=False)
        assert "the two were last level 2 h before that copy was written" in said

    def test_no_copy_and_no_answer(self) -> None:
        assert line(None, refreshed=False) == (
            "Sync status not checked: the record could not be fetched (origin did not answer, or "
            "has none) and no copy is here (git fetch origin refs/sync/status).")

    def test_a_record_that_was_fetched_and_cannot_be_read(self) -> None:
        assert line(None) == ("Sync status not checked: the record at origin is not one this script "
                              "can read (git fetch origin refs/sync/status).")

    @pytest.mark.parametrize("damaged", [
        {"state": "blocked", "blocked": {"check": None, "tip": None, "since": "x"}},
        {"at": "yesterday", "last_success_at": True, "ahead": "many", "requeued": ["x"], "told": None},
        {"here": 7, "github": 7, "ended_at": [], "stranded": [None]},
        {},
    ])
    def test_a_record_with_fields_of_another_shape_makes_a_line_and_never_raises(
            self, damaged: dict[str, Any]) -> None:
        assert isinstance(line(damaged), str)


class TestTheTimeItMayTake:
    def test_the_bounds_leave_the_hook_its_five_seconds(self) -> None:
        """The hook that runs this has 5 s for everything and prints nothing when they
        run out. One fetch, then local reads: each bound is part of that budget."""
        assert nudge.FETCH_TIMEOUT <= 1.0
        assert nudge.GIT_TIMEOUT <= 2.0


# ── in a checkout, with the record the real job writes ──────────────────────

def _git(*args: str, cwd: Path) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
                          env={**os.environ, **GIT_ENV})
    return done.stdout.strip()


class Checkout:
    """A repository standing in for origin, and a checkout of it."""

    def __init__(self, tmp_path: Path, *, origin: str | None = None, github: str | None = "set") -> None:
        self.home = tmp_path / "home.git"
        _git("init", "-q", "--bare", str(self.home), cwd=tmp_path)
        self.root = tmp_path / "checkout"
        _git("init", "-q", str(self.root), cwd=tmp_path)
        _git("remote", "add", "origin", origin or str(self.home), cwd=self.root)
        if github:
            _git("remote", "add", "github", "git@github.com:owner/repo.git", cwd=self.root)

    def write(self, rec: dict[str, Any] | str | bytes) -> None:
        """Put a record at origin. The script reads the clock itself, so a record's
        times are set from the clock here: written just now, level five minutes ago."""
        if isinstance(rec, dict):
            rec = {**rec, "at": time.time(), "ended_at": time.time(),
                   "last_success_at": time.time() - 5 * MINUTE}
        text = rec if isinstance(rec, (str, bytes)) else json.dumps(rec)
        raw = text if isinstance(text, bytes) else text.encode()
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.home, input=raw,
                              capture_output=True, check=True).stdout.decode().strip()
        _git("update-ref", "refs/sync/status", blob, cwd=self.home)

    def run(self, **env: str) -> str:
        done = subprocess.run(
            ["env", "-i", f"HOME={self.root}", "PATH=/usr/bin:/bin", *[f"{k}={v}" for k, v in env.items()],
             sys.executable, str(NUDGE_PATH), str(self.root)],
            capture_output=True, text=True, timeout=30, check=False)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()


class TestInACheckout:
    def test_the_record_is_fetched_and_said(self, tmp_path: Path) -> None:
        checkout = Checkout(tmp_path)
        checkout.write(record("push-refused", ahead=1))
        assert checkout.run() == "Sync with GitHub: sync push-refused: the push-refused sentence"

    def test_a_checkout_cloned_from_github_says_nothing_and_fetches_nothing(self, tmp_path: Path) -> None:
        checkout = Checkout(tmp_path, origin="git@github.com:owner/repo.git", github=None)
        assert checkout.run() == ""
        assert nudge.applies(checkout.root) is False

    def test_an_origin_that_is_github_s_decides_whatever_else_is_named(self, tmp_path: Path) -> None:
        checkout = Checkout(tmp_path, origin="https://github.com/owner/repo.git")
        assert nudge.applies(checkout.root) is False and checkout.run() == ""

    def test_another_origin_with_no_remote_named_github_says_nothing(self, tmp_path: Path) -> None:
        checkout = Checkout(tmp_path, github=None)
        checkout.write(record("push-refused", ahead=1))
        assert nudge.applies(checkout.root) is False and checkout.run() == ""

    def test_where_it_does_not_apply_nothing_is_fetched(
            self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
            capsys: pytest.CaptureFixture[str]) -> None:
        monkeypatch.delenv("CI", raising=False)
        monkeypatch.delenv("HG_SKIP_SYNC_NUDGE", raising=False)
        checkout = Checkout(tmp_path, github=None)
        checkout.write(record("push-refused", ahead=1))
        assert nudge.main([str(checkout.root)]) == 0 and capsys.readouterr().out == ""
        assert nudge.read_record(checkout.root) is None

    def test_an_origin_with_no_record_is_said_not_passed_over(self, tmp_path: Path) -> None:
        assert Checkout(tmp_path).run().startswith(
            "Sync status not checked: the record could not be fetched (origin did not answer, or has none)")

    def test_a_record_that_is_not_json_is_not_checked(self, tmp_path: Path) -> None:
        checkout = Checkout(tmp_path)
        checkout.write("not json at all")
        assert checkout.run().startswith(
            "Sync status not checked: the record at origin is not one this script can read")

    def test_a_record_with_bytes_that_are_no_text_still_gives_its_line(self, tmp_path: Path) -> None:
        """A step's output can end up in the job's sentence, bytes and all. The line is
        printed with what cannot be shown replaced; the session still gets it."""
        checkout = Checkout(tmp_path)
        text = json.dumps(record("push-refused", ahead=1) | {
            "at": time.time(), "ended_at": time.time(), "last_success_at": time.time(),
            "detail": "refused: caf\u00e9 PLACE"})
        checkout.write(text.encode().replace(b"PLACE", b"\xff\xfe bytes"))
        for encoding in ("ascii", "utf-8"):
            said = checkout.run(PYTHONIOENCODING=encoding)
            assert said.startswith("Sync with GitHub: sync push-refused: refused: caf") and "bytes" in said

    def test_git_s_own_variables_in_the_environment_do_not_point_it_elsewhere(
            self, tmp_path: Path) -> None:
        """A hook can be started with GIT_DIR set for some other repository."""
        checkout = Checkout(tmp_path)
        checkout.write(record("push-refused", ahead=1))
        elsewhere = tmp_path / "elsewhere"
        _git("init", "-q", str(elsewhere), cwd=tmp_path)
        said = checkout.run(GIT_DIR=str(elsewhere / ".git"), GIT_WORK_TREE=str(elsewhere))
        assert said == "Sync with GitHub: sync push-refused: the push-refused sentence"

    def test_an_origin_that_stopped_answering_leaves_the_last_copy_to_be_read(self, tmp_path: Path) -> None:
        checkout = Checkout(tmp_path)
        checkout.write(record("disputed", ahead=1))
        assert nudge.refresh(checkout.root) is True
        _git("remote", "set-url", "origin", str(tmp_path / "gone.git"), cwd=checkout.root)
        said = checkout.run()
        assert "sync disputed" in said and "which could not be refreshed" in said

    @pytest.mark.parametrize("variable", ["CI", "HG_SKIP_SYNC_NUDGE"])
    def test_ci_and_the_switch_make_no_call_and_no_line(self, tmp_path: Path, variable: str) -> None:
        checkout = Checkout(tmp_path)
        checkout.write(record("push-refused", ahead=1))
        assert checkout.run(**{variable: "1"}) == ""
        assert nudge.read_record(checkout.root) is None, "nothing was fetched"

    def test_run_in_this_process_it_prints_the_same_line(
            self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
            capsys: pytest.CaptureFixture[str]) -> None:
        monkeypatch.delenv("CI", raising=False)
        monkeypatch.delenv("HG_SKIP_SYNC_NUDGE", raising=False)
        for name, value in GIT_ENV.items():
            monkeypatch.setenv(name, value)
        checkout = Checkout(tmp_path)
        checkout.write(record("push-refused", ahead=1))
        assert nudge.main([str(checkout.root)]) == 0
        assert capsys.readouterr().out.strip() == (
            "Sync with GitHub: sync push-refused: the push-refused sentence")
        checkout.write("not json at all")
        assert nudge.refresh(checkout.root) is True and nudge.read_record(checkout.root) is None
        checkout.write("[1, 2]")
        assert nudge.refresh(checkout.root) is True and nudge.read_record(checkout.root) is None
        checkout.write(record("in-sync"))
        assert nudge.main([str(checkout.root)]) == 0 and capsys.readouterr().out == ""
        monkeypatch.setenv("CI", "1")
        checkout.write(record("push-refused", ahead=1))
        assert nudge.main([str(checkout.root)]) == 0 and capsys.readouterr().out == ""

    def test_something_unexpected_is_one_line_and_exit_zero(
            self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
            capsys: pytest.CaptureFixture[str]) -> None:
        monkeypatch.delenv("CI", raising=False)
        monkeypatch.delenv("HG_SKIP_SYNC_NUDGE", raising=False)

        def broken(root: Path) -> bool:
            raise RuntimeError("no")

        monkeypatch.setattr(nudge, "applies", broken)
        assert nudge.main([str(tmp_path)]) == 0
        assert capsys.readouterr().out.strip() == "Sync status not checked: unexpected RuntimeError."

    def test_a_git_that_cannot_be_started_is_no_answer(self, tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PATH", str(tmp_path))
        assert nudge.applies(tmp_path) is False

    def test_a_fetch_that_does_not_end_is_ended(self, tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
        slow = tmp_path / "bin"
        slow.mkdir()
        (slow / "git").write_text("#!/bin/sh\nsleep 30\n")
        (slow / "git").chmod(0o755)
        monkeypatch.setenv("PATH", f"{slow}:/usr/bin:/bin")
        monkeypatch.setattr(nudge, "FETCH_TIMEOUT", 0.3)
        started = time.monotonic()
        assert nudge.refresh(tmp_path) is False
        assert time.monotonic() - started < 5


def test_the_fields_read_are_the_fields_the_job_writes(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real job writes a record into a throwaway repository; every field the nudge
    reads is in it, and a blocked run written by the job comes out as the BLOCKED line."""
    from hglab import sync

    lab = make_lab(tmp_path, monkeypatch)
    config = lab.config()
    memory = sync.read_memory(config)
    memory["blocked"] = {"check": "scip-java", "tip": lab.dev(), "since": NOW - 2 * HOUR}
    memory["last_success_at"] = NOW - 3 * HOUR
    monkeypatch.setattr(sync.time, "time", lambda: NOW - 30)
    written = sync.publish_status(config, memory, sync.Report("blocked", "scip-java is red"), NOW - MINUTE)
    assert written["at"] == NOW - MINUTE and written["ended_at"] == NOW - 30, (
        "when the run began, and when it wrote this")
    reader = tmp_path / "reader"
    _git("init", "-q", str(reader), cwd=tmp_path)
    _git("remote", "add", "origin", str(lab.bare), cwd=reader)
    assert nudge.refresh(reader) is True
    read = nudge.read_record(reader)
    assert read == written
    assert set(record()) <= set(read), sorted(set(record()) - set(read))
    assert line(read) == (f"Sync with GitHub: sync BLOCKED: scip-java red at {lab.dev()[:8]} for 2 h: "
                          "nothing merged at origin since is on GitHub")


_HELPERS = ("sed -n '/^_append_cron_status()/,/^}/p; /^_append_nudge_line()/,/^}/p' ")


def _hook(root: Path, shared: Path, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """``_append_cron_status`` of the real ``session_start_logic.sh``, in a bare
    environment. Only the two helpers: sourcing the whole file runs the session start."""
    script = (f'REPO_ROOT="{root}"; eval "$({_HELPERS}\'{SESSION_START_LOGIC}\')"; '
              'SESSION_START_MESSAGE="first"; _append_cron_status; printf "%s" "$SESSION_START_MESSAGE"')
    del shared
    return subprocess.run(
        ["env", "-i", f"HOME={root}", "PATH=/usr/bin:/bin", *[f"{k}={v}" for k, v in (env or {}).items()],
         "bash", "-c", script], capture_output=True, text=True, timeout=30, check=False)


def test_the_hook_s_shell_appends_the_line_to_the_session_start_message(tmp_path: Path) -> None:
    """The sync line arrives as an item of its own, from the real script."""
    checkout = Checkout(tmp_path)
    checkout.write(record("push-refused", ahead=1))
    shared = checkout.root / ".agent" / "hooks" / "_shared"
    shared.mkdir(parents=True)
    (shared / "sync_status_nudge.py").write_text(NUDGE_PATH.read_text())
    done = _hook(checkout.root, shared)
    assert done.returncode == 0, done.stderr
    assert done.stdout == ("first\n\nALSO (separate item): Sync with GitHub: sync push-refused: "
                           "the push-refused sentence")


def test_the_sync_line_comes_before_the_scheduled_run_line(tmp_path: Path) -> None:
    shared = tmp_path / ".agent" / "hooks" / "_shared"
    shared.mkdir(parents=True)
    (shared / "sync_status_nudge.py").write_text("print('the sync line')\n")
    (shared / "cron_status_nudge.py").write_text("print('the scheduled-run line')\n")
    done = _hook(tmp_path, shared)
    assert done.stdout == ("first\n\nALSO (separate item): the sync line\n\n"
                           "ALSO (separate item): the scheduled-run line"), done.stderr


def test_the_two_scripts_run_side_by_side_not_one_after_the_other(tmp_path: Path) -> None:
    """The hook has 5 s in all and prints nothing when they run out. The scheduled-run
    script alone can take most of that; the sync script's fetch must not be added."""
    shared = tmp_path / ".agent" / "hooks" / "_shared"
    shared.mkdir(parents=True)
    for name in ("sync", "cron"):
        (shared / f"{name}_status_nudge.py").write_text(
            f"import time\ntime.sleep(1.5)\nprint('the {name} line')\n")
    started = time.monotonic()
    done = _hook(tmp_path, shared)
    took = time.monotonic() - started
    assert "the sync line" in done.stdout and "the cron line" in done.stdout, done.stderr
    assert took < 2.6, f"{took:.1f} s: the two ran one after the other"


def test_a_sync_script_that_is_missing_or_fails_costs_nothing(tmp_path: Path) -> None:
    shared = tmp_path / ".agent" / "hooks" / "_shared"
    shared.mkdir(parents=True)
    (shared / "cron_status_nudge.py").write_text("print('the scheduled-run line')\n")
    assert _hook(tmp_path, shared).stdout == "first\n\nALSO (separate item): the scheduled-run line"
    (shared / "sync_status_nudge.py").write_text("raise SystemExit(3)\n")
    assert _hook(tmp_path, shared).stdout == "first\n\nALSO (separate item): the scheduled-run line"
