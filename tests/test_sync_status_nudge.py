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


def record(state: str = "in-sync", *, ahead: int | None = 0, level: float | None = 5 * MINUTE,
           age: float = 2 * MINUTE, reachable: bool = True, **more: Any) -> dict[str, Any]:
    """A record as the job writes it: ended ``state`` ``age`` seconds ago, the trunks
    last level ``level`` seconds ago."""
    return {
        "run": 7, "at": NOW - age, "state": state, "detail": more.pop("detail", f"the {state} sentence"),
        "trunk": "dev", "here": TIP, "github": TIP, "ahead": ahead,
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

    def test_a_few_commits_ahead_for_a_few_minutes(self) -> None:
        """What a job that runs every five minutes looks like between two runs."""
        assert line(record("retry", ahead=3, level=10 * MINUTE)) == ""

    def test_just_under_both_thresholds(self) -> None:
        assert line(record("error", ahead=19, level=59 * MINUTE)) == ""

    def test_github_unreachable_for_a_while_with_nothing_to_publish(self) -> None:
        assert line(record("unreachable", ahead=0, level=3 * HOUR, reachable=False)) == ""


# ── the lag ─────────────────────────────────────────────────────────────────

class TestTheLagWhileGitHubIsReachable:
    def test_not_level_for_an_hour_is_a_warning_with_the_job_s_last_ending(self) -> None:
        said = line(record("error", ahead=2, level=60 * MINUTE, detail="the fetch failed"))
        assert said.startswith("Sync with GitHub: WARNING: origin's dev is 2 commit(s) ahead of GitHub's")
        assert "last level 60 min ago" in said
        assert "the job's last ending: error: the fetch failed" in said

    def test_twenty_commits_ahead_is_a_warning_however_recent(self) -> None:
        said = line(record("retry", ahead=20, level=4 * MINUTE))
        assert "WARNING: origin's dev is 20 commit(s) ahead of GitHub's" in said

    def test_an_hour_of_failures_with_nothing_ahead_is_still_a_warning(self) -> None:
        """Credentials that stopped working: nothing is ahead as far as origin knows,
        and nothing GitHub merges is coming home either."""
        said = line(record("error", ahead=0, level=90 * MINUTE, detail="GitHub would not have this machine"))
        assert "WARNING" in said and "holds nothing GitHub's lacks, as far as origin knows" in said
        assert "GitHub would not have this machine" in said

    def test_a_lag_never_measured_is_said_as_such(self) -> None:
        said = line(record("error", ahead=None, level=None, detail="x") | {"ahead": 25})
        assert "WARNING" in said and "when the two were last level is not recorded" in said

    def test_a_long_detail_is_cut(self) -> None:
        said = line(record("error", ahead=1, level=2 * HOUR, detail="word " * 200))
        assert len(said) < 500 and "…" in said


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

    def test_one_of_those_that_has_lasted_gets_the_lag_warning_as_well(self) -> None:
        said = line(record("fallback", ahead=2, level=2 * HOUR))
        assert "sync fallback: the fallback sentence" in said and "WARNING: origin's dev is 2" in said
        assert "the job's last ending" not in said, "its sentence is in the line already"

    def test_a_requeued_branch_that_is_not_merged(self) -> None:
        said = line(record(requeued=[{"branch": "sync-requeue/0123456789ab", "state": "red"}]))
        assert said == "Sync with GitHub: re-queued and not merged: sync-requeue/0123456789ab (red)"

    def test_a_commit_merged_at_origin_once_and_in_its_trunk_no_longer(self) -> None:
        said = line(record(stranded=[f"refs/sync/stranded/{TIP}"]))
        assert said == ("Sync with GitHub: 1 commit(s) merged at origin once and not in dev now: "
                        f"refs/sync/stranded/{TIP}")

    def test_what_a_run_said_once(self) -> None:
        said = line(record(told=["recording was owed since a waiver and the settings no longer name it"]))
        assert "the sync job says: recording was owed since a waiver" in said


# ── a record that is old, missing or unreadable ─────────────────────────────

class TestTheRecordItself:
    def test_one_older_than_fifteen_minutes_means_the_job_is_not_running(self) -> None:
        said = line(record("in-sync", age=16 * MINUTE))
        assert said == ("Sync with GitHub: WARNING: the sync job is not running: its last record is "
                        "16 min old (it ended in-sync)")

    def test_fifteen_minutes_is_not_yet_old(self) -> None:
        assert line(record("in-sync", age=15 * MINUTE)) == ""

    def test_an_old_copy_is_not_a_stopped_job_when_origin_did_not_answer(self) -> None:
        """An old copy is then all there is: it says nothing of whether the job runs."""
        assert line(record("in-sync", age=3 * HOUR), refreshed=False) == ""

    def test_what_an_old_copy_does_say_is_marked_as_not_refreshed(self) -> None:
        said = line(record("push-refused", ahead=1, age=3 * HOUR), refreshed=False)
        assert "sync push-refused" in said
        assert said.endswith("as of the record already here: origin did not answer (3 h old)")

    def test_no_record(self) -> None:
        assert line(None) == ("Sync status not checked: no record of it here "
                              "(git fetch origin refs/sync/status).")
        assert "origin did not answer and no record is here" in line(None, refreshed=False)

    @pytest.mark.parametrize("damaged", [
        {"state": "blocked", "blocked": {"check": None, "tip": None, "since": "x"}},
        {"at": "yesterday", "last_success_at": True, "ahead": "many", "requeued": ["x"], "told": None},
        {},
    ])
    def test_a_record_with_fields_of_another_shape_makes_a_line_and_never_raises(
            self, damaged: dict[str, Any]) -> None:
        assert isinstance(line(damaged), str)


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

    def write(self, rec: dict[str, Any] | str) -> None:
        """Put a record at origin. The script reads the clock itself, so a record's
        times are set from the clock here: written just now, level five minutes ago."""
        if isinstance(rec, dict):
            rec = {**rec, "at": time.time(), "last_success_at": time.time() - 5 * MINUTE}
        text = rec if isinstance(rec, str) else json.dumps(rec)
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.home, input=text,
                              capture_output=True, text=True, check=True).stdout.strip()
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
        assert Checkout(tmp_path).run().startswith("Sync status not checked: origin did not answer and no record")

    def test_a_record_that_is_not_json_is_not_checked(self, tmp_path: Path) -> None:
        checkout = Checkout(tmp_path)
        checkout.write("not json at all")
        assert checkout.run().startswith("Sync status not checked: no record of it here")

    def test_an_origin_that_stopped_answering_leaves_the_last_copy_to_be_read(self, tmp_path: Path) -> None:
        checkout = Checkout(tmp_path)
        checkout.write(record("disputed", ahead=1))
        assert nudge.refresh(checkout.root) is True
        _git("remote", "set-url", "origin", str(tmp_path / "gone.git"), cwd=checkout.root)
        said = checkout.run()
        assert "sync disputed" in said and "origin did not answer" in said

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
    written = sync.publish_status(config, memory, sync.Report("blocked", "scip-java is red"), NOW - MINUTE)
    reader = tmp_path / "reader"
    _git("init", "-q", str(reader), cwd=tmp_path)
    _git("remote", "add", "origin", str(lab.bare), cwd=reader)
    assert nudge.refresh(reader) is True
    read = nudge.read_record(reader)
    assert read == written
    assert set(record()) <= set(read), sorted(set(record()) - set(read))
    assert line(read) == (f"Sync with GitHub: sync BLOCKED: scip-java red at {lab.dev()[:8]} for 2 h: "
                          "nothing merged at origin since is on GitHub")


def test_the_hook_s_shell_appends_the_line_to_the_session_start_message(tmp_path: Path) -> None:
    """``_append_cron_status`` in the real ``session_start_logic.sh``, in a bare
    environment: the sync line arrives, as an item of its own."""
    checkout = Checkout(tmp_path)
    checkout.write(record("push-refused", ahead=1))
    shared = checkout.root / ".agent" / "hooks" / "_shared"
    shared.mkdir(parents=True)
    for name in ("session_start_logic.sh", "sync_status_nudge.py"):
        (shared / name).write_text((SESSION_START_LOGIC.parent / name).read_text())
    # Only the two helpers: sourcing the whole file runs the session-start logic.
    script = (f'REPO_ROOT="{checkout.root}"; '
              f"eval \"$(sed -n '/^_append_cron_status()/,/^}}/p; /^_append_nudge_line()/,/^}}/p' "
              f"'{shared}/session_start_logic.sh')\"; "
              'SESSION_START_MESSAGE="first"; _append_cron_status; printf "%s" "$SESSION_START_MESSAGE"')
    done = subprocess.run(["env", "-i", f"HOME={checkout.root}", "PATH=/usr/bin:/bin", "bash", "-c", script],
                          capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout == ("first\n\nALSO (separate item): Sync with GitHub: sync push-refused: "
                           "the push-refused sentence")
