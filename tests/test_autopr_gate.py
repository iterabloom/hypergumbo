# SPDX-License-Identifier: AGPL-3.0-or-later
"""``auto-pr`` in a checkout whose ``origin`` tests a branch and merges it itself.

How it works. When ``origin`` is not GitHub's and GitHub is the remote named
``github``, ``auto-pr`` opens no pull request and polls no CI server
(``scripts/lib/autopr-gate.sh``). It pushes the branch to ``origin`` and waits
for the word of the worker there, which it reads from
``refs/results/heads/<branch>``: merged, stale (rebase and push again), red,
held for the owner's approval, not judged, and so on. The run's exit code and
its terminal state say which.

What is real here and what is not. ``origin`` is the throwaway repository of
``tests/_homelab_harness.py``: the REAL push guard and queueing hook, and the
REAL worker, which a thread of the test drains while ``auto-pr`` runs as a
subprocess. So a push the guard would refuse is refused here, a result is
written by the code that writes it in the real arrangement, and an approval is
an approval ref pushed with the owner's id. Two things stand in: the pipeline
run (the harness's stub, told what each run finds) and GitHub (a second bare
repository for the branch pushes, and the forge harness's ``curl`` for its
API). Bash contributes no Python coverage.
"""
# covers: scripts/auto-pr
# covers: scripts/lib/autopr-gate.sh
# covers: scripts/lib/forgejo-api.sh

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from _forge_github_harness import bindir_with_fakes, calls, fake_repo, run_script
from _homelab_harness import Clone, Lab, gitio, lab_config, make_lab, worker

AUTO_PR = Path(__file__).resolve().parent.parent / "scripts" / "auto-pr"
BRANCH = "someone/feat/a-change"
CODE = {"src/app.py": "print('changed')\n"}
GOVERNED = {"GOVERNED.md": "the rules, changed\n"}
PIPELINE = {".woodpecker/woodpecker.yml": "steps:\n  - name: pytest\n    commands:\n      - echo other\n"}
API = "https://api.github.com/repos/owner/repo"

#: GitHub's answers: no pull request is open for a branch, and one asked for is #55.
GITHUB_ANSWERS = [
    {"match": "POST", "code": 201, "body": json.dumps({"number": 55})},
    {"match": "GET", "code": 200, "body": "[]"},
]


#: A time limit for a run that is to end held for the owner: a minute to get there, and
#: nothing once it has. With a limit of a few seconds instead, a busy machine ran out of
#: it before the change was held, and an idle one waited the rest out in every test.
UNTIL_HELD = "until held"

#: ``date``, whose clock jumps past any limit once THIS run has held the change: the gate
#: file says "held" and is newer than the run. (A file an earlier run left is not.)
HELD_CLOCK = """#!/bin/sh
if [ "$*" = "+%s" ] && [ -n "$HELD_SINCE" ] && [ "$HELD_FILE" -nt "$HELD_SINCE" ] \\
        && grep -q '^gate-held:' "$HELD_FILE"; then
    echo $(($({date} +%s) + 100000))
else
    exec {date} "$@"
fi
"""


class Gate:
    """A lab, an agent's clone of it with GitHub as a second remote, and a way to
    run ``auto-pr`` there while the lab's worker works."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        #: Seconds the stand-in worker waits between its hook's look at the queue and
        #: its own. Zero but for the test that shows the order holds whatever the wait.
        self.lag = 0.0
        self.tmp = tmp_path
        home = tmp_path / "home"
        home.mkdir()
        self.lab: Lab = make_lab(home, monkeypatch)
        self.agent: Clone = self.lab.clone("agent-a")
        self.owner: Clone = self.lab.clone("owner")
        self.github = tmp_path / "owner" / "repo.git"
        self.github.parent.mkdir()
        subprocess.run(["git", "init", "--quiet", "--bare", "--initial-branch=dev",
                        str(self.github)], check=True)
        self.agent.git("remote", "add", "github", str(self.github))
        self.agent.git("push", "--quiet", "github", "origin/dev:refs/heads/dev")
        self.bindir = bindir_with_fakes(tmp_path)
        clock = self.bindir / "date"
        clock.write_text(HELD_CLOCK.format(date=shutil.which("date")))
        clock.chmod(0o755)
        self.sentinel = tmp_path / "result.json"
        self.history = tmp_path / "history.jsonl"
        self.curl_log: Path | None = None
        self.errors: list[BaseException] = []

    # ── the agent's work ────────────────────────────────────────────────────

    def change(self, files: dict[str, str | None], branch: str = BRANCH,
               message: str = "a change") -> str:
        """A branch from origin's dev with one commit; its tip. Nothing is pushed."""
        self.agent.start(branch)
        return self.agent.commit(files, message)

    def move_dev(self, files: dict[str, str | None]) -> str:
        """Somebody else's change reaches origin's dev, as a merge there would."""
        other = self.lab.clone(None)
        other.git("checkout", "--quiet", "-B", "dev", "origin/dev")
        tip = other.commit(files, "somebody else's change")
        self.lab.bring(other.path, "dev")
        return tip

    # ── running auto-pr ─────────────────────────────────────────────────────

    def run(self, *argv: str, worker: bool = True, timeout: str = "30",
            mode: str = "--foreground",
            during: Callable[["Gate"], None] | None = None,
            env: dict[str, str] | None = None,
            answers: list[dict[str, Any]] | None = None) -> subprocess.CompletedProcess[str]:
        """``auto-pr`` in the agent's clone. While it runs, a thread drains the lab's
        queue as the worker does, calling ``during`` before each look at it."""
        stop = threading.Event()

        def work() -> None:
            try:
                while not stop.is_set():
                    # THE HOOK SEES AN ENTRY BEFORE THE WORKER TAKES IT. The queue is
                    # read first, then the hook runs, and the worker takes what is
                    # queued only in a round whose first reading was not empty. A push
                    # that lands after that reading waits for the next round. Read the
                    # other way round (hook, then drain), a push landing between the
                    # two was judged before any hook had seen it queued, and a test
                    # whose hook acts "once something is queued" then never acted.
                    queued = self.lab.queue()
                    if during is not None:
                        during(self)
                    time.sleep(self.lag)
                    if queued or during is None:
                        self.lab.drain()
                    time.sleep(0.05)
            except BaseException as error:  # shown by the test's own thread, after the run
                self.errors.append(error)

        thread = threading.Thread(target=work, daemon=True)
        if worker:
            thread.start()
        full_env = {
            "HYPERGUMBO_FORGE_BACKEND": "github", lab_config.PUSHER_VARIABLE: "agent-a",
            "AUTO_PR_SKIP_MANIFEST": "1", "AUTOPR_GATE_POLL_SECONDS": "0.2",
            "AUTOPR_HISTORY_FILE": str(self.history), "HG_GITHUB_USER": "someone",
        }
        # ``wait`` reads the watcher's result where a run leaves it by default.
        if mode == "--foreground" and "wait" not in argv:
            full_env["AUTOPR_RESULT_FILE"] = str(self.sentinel)
        if timeout == UNTIL_HELD:
            started = self.tmp / "run-started"
            started.write_text("")
            timeout = "60"
            full_env.update(HELD_SINCE=str(started),
                            HELD_FILE=str(self.agent.path / ".git" / "PR_PENDING"))
        full_env.update(env or {})
        args = argv if argv and argv[0] in ("gov-cleanup", "wait") else (
            mode, "--timeout", timeout, *argv)
        try:
            done, logs = run_script("auto-pr", self.agent.path, tuple(args),
                                    fixtures=GITHUB_ANSWERS if answers is None else answers,
                                    bindir=self.bindir, env=full_env)
        finally:
            stop.set()
            if worker:
                thread.join(timeout=60)
        self.curl_log = logs["curl"]
        assert self.errors == [], self.errors
        return done

    # ── what there is to see afterwards ─────────────────────────────────────

    def state(self) -> str:
        final: str = json.loads(self.sentinel.read_text())["final_state"]
        return final

    def record(self) -> dict[str, Any]:
        record: dict[str, Any] = json.loads(self.sentinel.read_text())
        return record

    def asked_github(self) -> list[dict[str, Any]]:
        return calls(self.curl_log)

    def on_github(self) -> dict[str, str]:
        return gitio.refs_under(self.github, "refs/heads/")

    def at_origin(self, branch: str = BRANCH) -> str:
        return self.lab.ref(f"refs/heads/{branch}")

    def pending(self) -> str | None:
        gate = self.agent.path / ".git" / "PR_PENDING"
        return gate.read_text().strip() if gate.exists() else None

    def local_branches(self) -> list[str]:
        return self.agent.git("branch", "--format=%(refname:short)").stdout.split()


@pytest.fixture()
def gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Gate:
    return Gate(tmp_path, monkeypatch)


def approve_when_held(branch: str = BRANCH) -> Callable[[Gate], None]:
    """For ``during``: the owner approves the branch's tip once the worker holds it."""
    approved: list[str] = []

    def act(gate: Gate) -> None:
        if approved or not gate.lab.ref(f"refs/results/heads/{branch}"):
            return
        result = gate.lab.result(branch)
        if result["state"] == "awaiting-approval":
            assert gate.owner.approve(result["tip"]).returncode == 0
            approved.append(result["tip"])

    return act


# ── a green change ──────────────────────────────────────────────────────────

class TestAGreenChange:
    def test_it_is_merged_by_origin_s_worker_under_the_id_that_was_pushed(self, gate: Gate) -> None:
        tip = gate.change(CODE)
        done = gate.run("--title", "a change")
        out = done.stdout + done.stderr
        assert done.returncode == 0, out
        assert gate.lab.dev() == tip, "the trunk is the very commit the agent made"
        assert gate.record()["final_state"] == "merged" and gate.record()["merged_sha"] == tip
        assert gate.record()["pr_number"] is None
        assert "CONVERGENCE VIOLATION" not in out

    def test_no_pull_request_is_opened_and_nothing_goes_to_github(self, gate: Gate) -> None:
        before = gate.on_github()
        gate.change(CODE)
        assert gate.run().returncode == 0
        assert gate.asked_github() == []
        assert gate.on_github() == before

    def test_the_checkout_is_left_on_dev_with_the_branch_gone_here_and_at_origin(
            self, gate: Gate) -> None:
        tip = gate.change(CODE)
        assert gate.run().returncode == 0
        assert gate.agent.sha() == tip
        assert gate.agent.git("branch", "--show-current").stdout.strip() == "dev"
        assert gate.local_branches() == ["dev"]
        assert gate.at_origin() == "" and gate.pending() is None

    def test_the_run_is_in_the_ledger_as_merged(self, gate: Gate) -> None:
        gate.change(CODE)
        assert gate.run().returncode == 0
        rows = [json.loads(line) for line in gate.history.read_text().splitlines()]
        assert [row["final_state"] for row in rows] == ["merged"]

    def test_the_tracker_item_is_told_there_was_no_pull_request(
            self, gate: Gate, tmp_path: Path) -> None:
        said = tmp_path / "tracker-said.txt"
        tracker = tmp_path / "tracker"
        tracker.write_text(f'#!/usr/bin/env bash\necho "$*" >> "{said}"\n')
        tracker.chmod(0o755)
        tip = gate.change(CODE)
        assert gate.run("--tracker-id", "WI-some-item",
                        env={"AUTOPR_TRACKER_CMD": str(tracker)}).returncode == 0
        text = said.read_text()
        assert "discuss WI-some-item" in text and "with no pull request" in text
        assert tip[:12] in text and "PR #" not in text


# ── the trunk moves ─────────────────────────────────────────────────────────

class TestTheTrunkMoves:
    def test_a_trunk_that_moved_before_the_run_is_rebased_onto_before_the_push(
            self, gate: Gate) -> None:
        first = gate.change(CODE)
        theirs = gate.move_dev({"docs/other.md": "theirs\n"})
        done = gate.run()
        assert done.returncode == 0, done.stdout + done.stderr
        assert "has moved: rebasing" in done.stdout
        merged = gate.lab.dev()
        assert merged != first and gate.record()["merged_sha"] == merged
        assert gitio.is_ancestor(gate.lab.bare, theirs, merged)
        assert len(gate.lab.runs()) == 1, "no run was spent on a tip that could not merge"

    def test_a_stale_result_is_answered_with_a_rebase_and_a_second_push(self, gate: Gate) -> None:
        """The trunk moves after the push and before the worker reaches the branch."""
        gate.change(CODE)
        moved: list[str] = []

        def move_once(g: Gate) -> None:
            if not moved and g.lab.queue():
                moved.append(g.move_dev({"docs/other.md": "theirs\n"}))

        done = gate.run(during=move_once)
        out = done.stdout + done.stderr
        assert done.returncode == 0, out
        assert "origin's worker: stale" in out and "has moved: rebasing" in out
        assert gate.state() == "merged"
        assert gitio.is_ancestor(gate.lab.bare, moved[0], gate.lab.dev())
        assert gate.agent.sha() == gate.lab.dev()

    def test_a_trunk_that_keeps_moving_ends_the_run_and_merges_nothing(self, gate: Gate) -> None:
        gate.change(CODE)
        count = [0]

        def always(g: Gate) -> None:
            if g.lab.queue():
                count[0] += 1
                g.move_dev({f"docs/other-{count[0]}.md": "theirs\n"})

        done = gate.run(during=always, env={"AUTOPR_GATE_MAX_STALE": "2"})
        assert done.returncode == 1 and gate.state() == "failed_gate_stale"
        assert "moved under this branch 3 times" in done.stdout

    def test_a_branch_that_holds_a_merge_commit_is_never_rebased(self, gate: Gate) -> None:
        gate.change(CODE)
        gate.agent.git("checkout", "--quiet", "-b", "side", "origin/dev")
        gate.agent.commit({"side.txt": "side\n"}, "on the side")
        gate.agent.git("checkout", "--quiet", BRANCH)
        gate.agent.git("merge", "--quiet", "--no-ff", "-m", "a merge", "side")
        tip = gate.agent.sha()
        gate.move_dev({"docs/other.md": "theirs\n"})
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "blocked_merge_branch_base_moved"
        assert gate.agent.sha() == tip and gate.at_origin() == ""

    def test_a_branch_that_does_not_rebase_is_left_as_it_was(self, gate: Gate) -> None:
        tip = gate.change(CODE)
        gate.move_dev({"src/app.py": "print('theirs')\n"})
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "failed_gate_rebase"
        assert gate.agent.sha() == tip and gate.at_origin() == ""
        assert gate.agent.git("status", "--porcelain").stdout.strip() == ""


# ── a red run, and one that was not judged ──────────────────────────────────

class TestARunThatDoesNotMerge:
    def test_a_red_run_ends_the_run_with_the_log(self, gate: Gate) -> None:
        tip = gate.change(CODE)
        before = gate.lab.dev()
        gate.lab.plan(steps={"lint": 0, "pytest": 1}, log="E   assert 1 == 2\n")
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "ci_failed"
        assert "assert 1 == 2" in done.stdout
        assert gate.lab.dev() == before and gate.agent.sha() == tip
        assert BRANCH in gate.local_branches() and gate.pending() is None

    def test_running_again_on_the_same_commit_asks_the_worker_again(self, gate: Gate) -> None:
        """A second push of the same commit is no push to git, and queues nothing."""
        tip = gate.change(CODE)
        gate.lab.plan(steps={"lint": 0, "pytest": 1})
        assert gate.run().returncode == 1
        gate.lab.plan()
        done = gate.run()
        assert done.returncode == 0, done.stdout + done.stderr
        assert "Asking again" in done.stdout
        assert gate.lab.dev() == tip and len(gate.lab.runs()) == 2

    def test_a_result_about_an_older_tip_is_not_taken_for_this_one(self, gate: Gate) -> None:
        gate.change(CODE)
        gate.lab.plan(steps={"lint": 0, "pytest": 1})
        assert gate.run().returncode == 1
        gate.lab.plan()
        fixed = gate.agent.commit({"src/app.py": "print('fixed')\n"}, "the fix")
        done = gate.run()
        assert done.returncode == 0, done.stdout + done.stderr
        assert gate.lab.dev() == fixed and gate.state() == "merged"

    def test_a_late_word_about_the_tip_before_is_not_taken_for_this_one(self, gate: Gate) -> None:
        """The worker was still running the older tip when the newer one was pushed, and
        its red for the older one is written AFTER that push: a new result, about a
        commit this run did not push."""
        older = gate.change(CODE)
        assert gate.run(worker=False, timeout="2").returncode == 2
        for entry in (gate.lab.state / "queue").iterdir():
            entry.unlink()                       # that run of the older tip is "under way"
        newer = gate.agent.commit({"src/app.py": "print('newer')\n"}, "more")
        said: list[str] = []

        def the_older_run_ends_red(g: Gate) -> None:
            if not said and g.lab.queue():
                worker.leave_result(g.lab.config(), BRANCH, older,
                                    worker.Outcome("red", "a step failed on the older tip"))
                said.append(older)
                time.sleep(1.5)                  # several of the run's looks at origin

        done = gate.run(during=the_older_run_ends_red)
        assert done.returncode == 0, done.stdout + done.stderr
        assert said == [older] and gate.lab.dev() == newer and gate.state() == "merged"

    def test_a_machine_s_failure_is_not_a_red(self, gate: Gate) -> None:
        gate.change(CODE)
        before = gate.lab.dev()
        gate.lab.plan(machine_failure="docker would not start")
        done = gate.run()
        assert done.returncode == 3 and gate.state() == "gate_not_judged"
        assert "this is not a red" in done.stdout and gate.lab.dev() == before

    def test_a_branch_that_changes_nothing_is_said_to(self, gate: Gate) -> None:
        gate.agent.start(BRANCH)
        gate.agent.commit({}, "an empty commit")
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "failed_gate_no_changes"


# ── nothing in time, nothing reachable, nothing queued ──────────────────────

class TestWhenTheWordDoesNotCome:
    def test_no_result_in_time_ends_with_its_own_code_and_the_branch_stays_queued(
            self, gate: Gate) -> None:
        tip = gate.change(CODE)
        done = gate.run(worker=False, timeout="2")
        assert done.returncode == 2 and gate.state() == "gate_timeout"
        assert gate.at_origin() == tip and len(gate.lab.queue()) == 1
        assert not (gate.agent.path / ".git" / "PR_QUEUE").exists()

    def test_running_again_goes_on_waiting_and_pushes_nothing_twice(self, gate: Gate) -> None:
        tip = gate.change(CODE)
        assert gate.run(worker=False, timeout="2").returncode == 2
        done = gate.run()
        assert done.returncode == 0, done.stdout + done.stderr
        assert "📤 Pushing" not in done.stdout
        assert gate.lab.dev() == tip and len(gate.lab.runs()) == 1

    def test_an_origin_that_cannot_be_reached_fails_the_run_and_queues_nothing(
            self, gate: Gate) -> None:
        tip = gate.change(CODE)
        gate.agent.git("remote", "set-url", "origin", str(gate.tmp / "nowhere.git"))
        done = gate.run()
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "failed_gate_unreachable", out
        assert "Nothing was pushed and nothing is queued" in out
        assert not (gate.agent.path / ".git" / "PR_QUEUE").exists()
        assert gate.agent.sha() == tip and gate.asked_github() == []

    def test_a_push_the_guard_refuses_is_said_in_the_guard_s_words(self, gate: Gate) -> None:
        gate.change(CODE, branch="sync-requeue/mine")
        done = gate.run()
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "gate_push_refused", out
        assert "the sync job queues, moves and removes these itself" in out


# ── what is refused before anything is pushed ───────────────────────────────

class TestRefusedBeforeAnyPush:
    def _nothing_happened(self, gate: Gate, tip: str) -> None:
        assert gate.at_origin() == "" and gate.lab.queue() == []
        assert gate.agent.sha() == tip and gate.asked_github() == []

    def test_a_target_other_than_dev(self, gate: Gate) -> None:
        tip = gate.change(CODE)
        done = gate.run(env={"BASE_BRANCH": "main"})
        assert done.returncode == 1 and gate.state() == "failed_gate_target"
        self._nothing_happened(gate, tip)

    def test_a_queue_file_an_older_auto_pr_left_stops_the_run_which_says_how_to_deliver_it(
            self, gate: Gate) -> None:
        tip = gate.change(CODE)
        queue = gate.agent.path / ".git" / "PR_QUEUE"
        entry = ('{"vpr":1,"branch":"someone/feat/earlier","base":"dev","title":"earlier",'
                 '"desc":"","sha":"0","ts":"2026-01-01T00:00:00Z"}\n')
        queue.write_text(entry)
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "failed_queue_left_over"
        assert "Check out its last branch (someone/feat/earlier)" in done.stdout
        assert queue.read_text() == entry
        self._nothing_happened(gate, tip)

    def test_gov_on_a_change_no_owner_has_to_approve(self, gate: Gate) -> None:
        """The worker would merge it on green, which is not what --gov asked for."""
        tip = gate.change(CODE)
        done = gate.run("--gov")
        assert done.returncode == 1 and gate.state() == "failed_gov_nothing_governed"
        assert "Nothing was pushed" in done.stdout
        self._nothing_happened(gate, tip)

    def test_a_remote_named_github_that_is_not_github_s(self, gate: Gate) -> None:
        tip = gate.change(CODE)
        gate.agent.git("remote", "set-url", "github", "git@example.invalid:x.git")
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "refused_remote_not_github"
        assert "is not a github.com repository" in done.stdout + done.stderr
        self._nothing_happened(gate, tip)


# ── a change the owner has to approve ───────────────────────────────────────

def _draft_asked(gate: Gate) -> dict[str, Any]:
    posts = [c for c in gate.asked_github() if c["method"] == "POST"]
    assert len(posts) == 1 and posts[0]["url"] == f"{API}/pulls", posts
    asked: dict[str, Any] = json.loads(posts[0]["data"])
    return asked


class TestAChangeTheOwnerApproves:
    def test_an_approval_that_comes_while_the_run_waits_merges_it(self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        done = gate.run("--gov", "--title", "the rules", "--description", "why",
                        during=approve_when_held())
        out = done.stdout + done.stderr
        assert done.returncode == 0, out
        assert gate.state() == "merged" and gate.lab.dev() == tip
        assert "holds it for the owner's approval" in out
        assert len(gate.lab.approvals()) == 1 and gate.pending() is None

    def test_the_owner_is_given_a_draft_pull_request_to_read_and_told_not_to_merge_it(
            self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        done = gate.run("--gov", "--title", "the rules", "--description", "why",
                        during=approve_when_held())
        asked = _draft_asked(gate)
        assert asked["draft"] is True and asked["head"] == BRANCH and asked["base"] == "dev"
        assert asked["title"] == "the rules"
        assert asked["body"].startswith("**For reading only: do not merge this pull request.**")
        assert asked["body"].rstrip().endswith("why")
        assert gate.on_github()[f"refs/heads/{BRANCH}"] == tip
        assert "To read: https://github.com/owner/repo/pull/55" in done.stdout
        assert gate.record()["pr_number"] == 55

    def test_a_governed_change_is_held_without_the_flag_too(self, gate: Gate) -> None:
        """The worker decides what needs the owner, not the flag."""
        tip = gate.change(GOVERNED)
        done = gate.run(during=approve_when_held())
        assert done.returncode == 0, done.stdout + done.stderr
        assert "need the owner's approval" in done.stdout
        assert _draft_asked(gate)["draft"] is True and gate.lab.dev() == tip

    def test_with_no_approval_in_the_run_s_time_it_ends_pending_and_keeps_the_gate_file(
            self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        before = gate.lab.dev()
        done = gate.run("--gov", timeout=UNTIL_HELD)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "governance_pending", out
        assert gate.pending() == f"gate-held:{BRANCH}"
        assert gate.lab.dev() == before and gate.agent.sha() == tip
        assert "hg-approve" in out and "Not approved in this run's time" in out

    def test_run_again_after_the_approval_it_finishes(self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout=UNTIL_HELD).returncode == 0
        assert gate.owner.approve(tip).returncode == 0
        gate.lab.drain()
        assert gate.lab.dev() == tip
        done = gate.run("--gov")
        assert done.returncode == 0 and gate.state() == "merged", done.stdout + done.stderr
        assert gate.local_branches() == ["dev"] and gate.pending() is None
        assert len(gate.lab.runs()) == 1, "nothing was run a second time"

    def test_gov_cleanup_by_branch_name_finishes_it_too(self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout=UNTIL_HELD).returncode == 0
        refused = gate.run("gov-cleanup", BRANCH)
        assert refused.returncode == 1 and gate.state() == "failed_not_merged"
        assert BRANCH in gate.local_branches() and gate.pending() == f"gate-held:{BRANCH}"
        assert gate.owner.approve(tip).returncode == 0
        gate.lab.drain()
        done = gate.run("gov-cleanup", BRANCH)
        assert done.returncode == 0 and gate.state() == "merged", done.stdout + done.stderr
        assert gate.local_branches() == ["dev"] and gate.pending() is None
        assert gate.at_origin() == ""

    def test_one_approval_carries_the_change_over_a_rebase(self, gate: Gate) -> None:
        """Approved, and then the trunk moves before the worker merges it. The run
        made again rebases and pushes, and the worker merges on the approval it has."""
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout=UNTIL_HELD).returncode == 0
        theirs = gate.move_dev({"docs/other.md": "theirs\n"})
        assert gate.owner.approve(tip).returncode == 0
        gate.lab.drain()
        assert gate.lab.result(BRANCH)["state"] == "stale" and gate.lab.dev() == theirs
        done = gate.run("--gov")
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        merged = gate.lab.dev()
        assert merged != tip and gitio.is_ancestor(gate.lab.bare, theirs, merged)
        assert len(gate.lab.approvals()) == 1, "the owner was asked once"
        assert gate.on_github()[f"refs/heads/{BRANCH}"] == merged, (
            "the pull request's head is the commit that merged, or it never shows as merged")

    def test_when_github_cannot_be_reached_the_owner_is_given_the_command_to_read_it(
            self, gate: Gate) -> None:
        gate.change(GOVERNED)
        gate.agent.git("remote", "set-url", "github", str(gate.tmp / "owner" / "gone.git"))
        done = gate.run("--gov", timeout=UNTIL_HELD)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "governance_pending", out
        assert f"git fetch origin {BRANCH} && git diff origin/dev...FETCH_HEAD" in out
        assert [c for c in gate.asked_github() if c["method"] == "POST"] == []

    def test_with_no_github_credential_nothing_is_sent_there(self, gate: Gate) -> None:
        before = gate.on_github()
        gate.change(GOVERNED)
        done = gate.run("--gov", timeout=UNTIL_HELD, env={"HG_GITHUB_TOKEN": ""})
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "governance_pending", out
        assert "no GitHub credential here" in out and "git diff origin/dev...FETCH_HEAD" in out
        assert gate.asked_github() == [] and gate.on_github() == before

    def test_the_branch_put_on_github_is_removed_once_github_s_dev_holds_it(
            self, gate: Gate) -> None:
        """Sooner would close the pull request unmerged; never would leave one branch
        there for every approved change."""
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", during=approve_when_held()).returncode == 0
        assert f"refs/heads/{BRANCH}" in gate.on_github()
        gate.change(CODE, branch="someone/feat/next")
        assert gate.run().returncode == 0
        assert f"refs/heads/{BRANCH}" in gate.on_github(), "GitHub's dev does not hold it yet"
        gitio.git(gate.github, "update-ref", "refs/heads/dev", tip)       # the sync published it
        gate.change({"src/more.py": "x = 1\n"}, branch="someone/feat/third")
        assert gate.run().returncode == 0
        assert list(gate.on_github()) == ["refs/heads/dev"]


# ── a change to the pipeline's own files ────────────────────────────────────

class TestAChangeToThePipeline:
    def test_it_is_opened_on_github_for_the_server_and_the_owner(self, gate: Gate) -> None:
        tip = gate.change(PIPELINE)
        before = gate.lab.dev()
        done = gate.run("--title", "the pipeline")
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "governance_pending", out
        posts = [json.loads(c["data"]) for c in gate.asked_github() if c["method"] == "POST"]
        assert len(posts) == 1 and "draft" not in posts[0] and posts[0]["head"] == BRANCH
        assert gate.on_github()[f"refs/heads/{BRANCH}"] == tip
        assert gate.lab.dev() == before and gate.lab.runs() == []
        assert "gov-cleanup 55" in out and gate.pending() == f"gate-held:{BRANCH}"


# ── detached, as an agent runs it ───────────────────────────────────────────

class TestDetached:
    def test_the_watcher_merges_it_and_wait_says_so(self, gate: Gate) -> None:
        tip = gate.change(CODE)
        handle = gate.agent.path / ".git" / "AUTOPR_WATCH.json"
        started = gate.run(mode="--detach")
        assert started.returncode == 0, started.stdout + started.stderr
        assert handle.exists()
        waited = gate.run("wait", "30")
        out = waited.stdout + waited.stderr
        assert waited.returncode == 0 and "merged" in out, out
        assert gate.lab.dev() == tip


# ── gov-cleanup and the gate file, with a pull request on GitHub ────────────

class TestGovCleanupKeepsTheGateFileUntilTheMerge:
    """``PR_PENDING`` is there because a change waits for the owner. Asking whether it
    has merged must not remove it; only the cleanup after a merge does."""

    def _cleanup(self, tmp_path: Path, answer: dict[str, Any], about: str = "42") -> tuple[int, bool]:
        repo = fake_repo(tmp_path, "https://github.com/o/r.git")
        gate_file = repo / ".git" / "PR_PENDING"
        gate_file.write_text(f"{about}\n")
        done, _ = run_script(
            "auto-pr", repo, ("gov-cleanup", "42"), fixtures=[answer],
            bindir=bindir_with_fakes(tmp_path),
            env={"AUTOPR_RESULT_FILE": str(tmp_path / "result.json"),
                 "AUTOPR_HISTORY_FILE": str(tmp_path / "history.jsonl")})
        return done.returncode, gate_file.exists()

    def test_a_pull_request_that_is_not_merged_yet(self, tmp_path: Path) -> None:
        body = json.dumps({"merged": False, "head": {"ref": "feat"}, "base": {"ref": "dev"}})
        assert self._cleanup(tmp_path, {"match": "GET", "code": 200, "body": body}) == (1, True)

    def test_a_question_github_does_not_answer(self, tmp_path: Path) -> None:
        assert self._cleanup(tmp_path, {"match": "GET", "code": 500, "body": "{}"}) == (1, True)

    _CLOSED = {"match": "GET", "code": 200, "body": json.dumps(
        {"merged": False, "state": "closed", "head": {"ref": "feat"}, "base": {"ref": "dev"}})}

    def test_a_pull_request_closed_without_a_merge_waits_for_nobody(self, tmp_path: Path) -> None:
        """Kept for ever, the file would stop every later run, with no command to end it."""
        assert self._cleanup(tmp_path, self._CLOSED) == (1, False)
        assert json.loads((tmp_path / "result.json").read_text())["final_state"] == "closed_unmerged"

    def test_a_closed_pull_request_does_not_release_a_file_about_another(self, tmp_path: Path) -> None:
        assert self._cleanup(tmp_path, self._CLOSED, about="57") == (1, True)


# ══ What an independent review found, one test for each ═════════════════════
#
# The review ran the first version of this way of merging against the same real
# guard and worker and reproduced each of these. The classes below are grouped
# by the rule that now prevents them (the four rules at the top of
# ``scripts/lib/autopr-gate.sh``).

OTHER = "someone/feat/unfinished"

#: Stands in for ``smart-test --manifest``: it writes the test manifest with the
#: time in its first line, as the real one does, so writing it again always
#: changes the file.
MANIFEST_CMD = """#!/usr/bin/env bash
mkdir -p .ci
{ echo "# Generated by smart-test at $(date +%s.%N)"; echo "# Mode: sliced"; echo "tests/test_$(git branch --show-current | tr / _).py"; } > .ci/affected-tests.txt
"""


def _with_manifest(gate: Gate) -> dict[str, str]:
    """The environment for a run with the manifest step ON."""
    command = gate.tmp / "manifest-cmd"
    command.write_text(MANIFEST_CMD)
    command.chmod(0o755)
    return {"AUTO_PR_SKIP_MANIFEST": "", "AUTOPR_MANIFEST_CMD": str(command)}


#: A change that carries a manifest, as every real one does.
OLD_MANIFEST = {".ci/affected-tests.txt": "# Generated by smart-test at some earlier time\n# Mode: sliced\n"}


def _log_of_dev(gate: Gate) -> list[str]:
    return gitio.git(gate.lab.bare, "log", "--format=%s", "refs/heads/dev").splitlines()


class TestTheRunIsAboutOneBranchNotAboutWhatIsCheckedOut:
    def test_another_branch_checked_out_while_the_run_waits_is_not_what_gets_merged(
            self, gate: Gate) -> None:
        """Somebody starts other work in the checkout while the run waits, and the trunk
        moves. The run rebases and pushes the branch it was asked about, in a work tree
        of its own; the unfinished branch is neither merged nor touched."""
        gate.change(CODE, message="the intended change")
        done_once: list[str] = []

        def start_other_work(g: Gate) -> None:
            if not done_once and g.lab.queue():
                g.agent.git("checkout", "--quiet", "-b", OTHER)
                done_once.append(g.agent.commit({"wip.txt": "half done\n"}, "UNFINISHED, not for merge"))
                g.move_dev({"docs/other.md": "theirs\n"})

        done = gate.run(during=start_other_work)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        log = _log_of_dev(gate)
        assert "the intended change" in log and "UNFINISHED, not for merge" not in log
        assert gate.agent.git("branch", "--show-current").stdout.strip() == OTHER
        assert gate.agent.sha() == done_once[0], "the unfinished work is as it was left"
        assert gate.at_origin(OTHER) == ""

    def test_a_commit_added_to_the_branch_while_the_run_waits_is_not_deleted(
            self, gate: Gate) -> None:
        pushed = gate.change(CODE)
        late: list[str] = []

        def commit_more(g: Gate) -> None:
            if not late and g.lab.queue():
                late.append(g.agent.commit({"src/later.py": "y = 2\n"}, "added while it waited"))

        done = gate.run(during=commit_more)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert gate.lab.dev() == pushed and gate.record()["merged_sha"] == pushed
        assert BRANCH in gate.local_branches(), "the branch holds a commit that is nowhere else"
        assert gate.agent.git("rev-parse", BRANCH).stdout.strip() == late[0]
        assert "Keeping local branch" in out

    def test_a_commit_added_before_a_rebase_round_ends_the_run_and_is_not_pushed(
            self, gate: Gate) -> None:
        """The run was asked to merge the branch as it stood."""
        gate.change(CODE)
        late: list[str] = []

        def commit_more_and_move_the_trunk(g: Gate) -> None:
            if not late and g.lab.queue():
                late.append(g.agent.commit({"src/later.py": "y = 2\n"}, "added while it waited"))
                g.move_dev({"docs/other.md": "theirs\n"})

        done = gate.run(during=commit_more_and_move_the_trunk)
        assert done.returncode == 1 and gate.state() == "failed_gate_branch_moved"
        assert "added while it waited" not in _log_of_dev(gate)
        assert gate.agent.git("rev-parse", BRANCH).stdout.strip() == late[0]

    def test_the_hook_acts_before_the_worker_takes_the_entry_however_slow_the_worker(
            self, gate: Gate) -> None:
        """The same case with a worker that looks at the queue a while after its hook
        did, so that the push lands between the two looks. Taken in that round, the
        commit was merged before the hook had seen anything queued (a run of this
        test's sibling failed that way on the CI server)."""
        gate.lag = 0.4
        gate.change(CODE)
        late: list[str] = []

        def commit_more_and_move_the_trunk(g: Gate) -> None:
            if not late and g.lab.queue():
                late.append(g.agent.commit({"src/later.py": "y = 2\n"}, "added while it waited"))
                g.move_dev({"docs/other.md": "theirs\n"})

        done = gate.run(during=commit_more_and_move_the_trunk)
        assert late, "the hook saw the entry queued"
        assert done.returncode == 1 and gate.state() == "failed_gate_branch_moved"
        assert "added while it waited" not in _log_of_dev(gate)

    def test_a_detached_head_is_said_to_be_one(self, gate: Gate) -> None:
        gate.change(CODE)
        gate.agent.git("checkout", "--quiet", "--detach")
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "failed_gate_no_branch"
        assert "HEAD is detached" in done.stdout and "could not be reached" not in done.stdout


class TestTheRebaseIsMadeInAWorkTreeOfTheRunSOwn:
    def test_a_file_changed_and_not_committed_does_not_stop_it_and_stays_as_it_is(
            self, gate: Gate) -> None:
        """Pending tracker data is the ordinary state of a checkout."""
        gate.change(CODE)
        (gate.agent.path / "README.md").write_text("a repository, with a note not committed\n")
        gate.move_dev({"docs/other.md": "theirs\n"})
        done = gate.run()
        assert done.returncode == 0 and gate.state() == "merged", done.stdout + done.stderr
        assert (gate.agent.path / "README.md").read_text() == "a repository, with a note not committed\n"

    def test_when_the_trunk_changed_that_same_file_the_run_stops_and_nothing_is_lost(
            self, gate: Gate) -> None:
        tip = gate.change(CODE)
        (gate.agent.path / "README.md").write_text("mine, not committed\n")
        gate.move_dev({"README.md": "theirs\n"})
        done = gate.run()
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "failed_gate_rebase", out
        assert "changed here and not committed" in out
        assert (gate.agent.path / "README.md").read_text() == "mine, not committed\n"
        assert gate.agent.sha() == tip and gate.at_origin() == ""

    def test_a_rebase_somebody_has_in_progress_is_not_aborted(self, gate: Gate) -> None:
        gate.change(CODE)
        gate.move_dev({"docs/other.md": "theirs\n"})
        theirs = gate.agent.path / ".git" / "rebase-merge"
        theirs.mkdir()
        (theirs / "head-name").write_text("refs/heads/something\n")
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "failed_gate_rebase"
        assert "a rebase or a merge is in progress" in done.stdout
        assert (theirs / "head-name").exists(), "their rebase is as they left it"

    def test_no_work_tree_of_the_run_is_left_behind(self, gate: Gate) -> None:
        gate.change(CODE)
        gate.move_dev({"docs/other.md": "theirs\n"})
        assert gate.run().returncode == 0
        listed = gate.agent.git("worktree", "list", "--porcelain").stdout
        assert listed.count("worktree ") == 1, listed


class TestTheTestManifestDoesNotStopARebase:
    """Every change carries its own version of the manifest, so two changes that are
    otherwise unrelated conflict in it whenever one is rebased over the other."""

    def test_two_unrelated_changes_that_both_carry_a_manifest(self, gate: Gate) -> None:
        gate.change({**CODE, ".ci/affected-tests.txt": "# mine\ntests/test_mine.py\n"})
        theirs = gate.move_dev({"docs/other.md": "theirs\n",
                                ".ci/affected-tests.txt": "# theirs\ntests/test_theirs.py\n"})
        done = gate.run()
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert gitio.is_ancestor(gate.lab.bare, theirs, gate.lab.dev())
        assert gate.lab.show("refs/heads/dev:.ci/affected-tests.txt") == "# mine\ntests/test_mine.py"
        assert gate.lab.show("refs/heads/dev:docs/other.md") == "theirs"

    def test_a_manifest_in_a_commit_of_its_own_is_carried_too(self, gate: Gate) -> None:
        gate.change(CODE)
        gate.agent.commit({".ci/affected-tests.txt": "# mine\ntests/test_mine.py\n"}, "ci: test manifest")
        gate.move_dev({".ci/affected-tests.txt": "# theirs\ntests/test_theirs.py\n"})
        done = gate.run()
        assert done.returncode == 0 and gate.state() == "merged", done.stdout + done.stderr
        assert gate.lab.show("refs/heads/dev:.ci/affected-tests.txt") == "# mine\ntests/test_mine.py"

    def test_a_conflict_in_any_other_file_still_stops_it(self, gate: Gate) -> None:
        gate.change({**CODE, ".ci/affected-tests.txt": "# mine\n"})
        gate.move_dev({"src/app.py": "print('theirs')\n", ".ci/affected-tests.txt": "# theirs\n"})
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "failed_gate_rebase"
        assert "src/app.py" in done.stdout


class TestARunMadeAgainKeepsItsCommit:
    """With the manifest step on. It writes the time into the file, so every time it
    runs the commit is amended: the owner's approval and the worker's word are then
    about a commit that is gone."""

    def test_the_first_run_writes_the_manifest_into_the_commit(self, gate: Gate) -> None:
        before = gate.change({**CODE, **OLD_MANIFEST})
        done = gate.run(env=_with_manifest(gate))
        assert done.returncode == 0, done.stdout + done.stderr
        assert gate.lab.dev() != before
        assert "Generated by smart-test" in gate.lab.show("refs/heads/dev:.ci/affected-tests.txt")

    def test_a_run_made_again_after_a_timeout_pushes_the_same_commit(self, gate: Gate) -> None:
        gate.change({**CODE, **OLD_MANIFEST})
        env = _with_manifest(gate)
        assert gate.run(worker=False, timeout="2", env=env).returncode == 2
        pushed = gate.at_origin()
        again = gate.run(worker=False, timeout="2", env=env)
        out = again.stdout + again.stderr
        assert again.returncode == 2, out
        assert "left as committed" in out and "📤 Pushing" not in out
        assert gate.at_origin() == pushed == gate.agent.sha(), "the commit is the one origin has"
        done = gate.run(env=env)
        assert done.returncode == 0, done.stdout + done.stderr
        assert gate.lab.dev() == pushed and len(gate.lab.runs()) == 1

    def test_run_again_after_the_approval_and_the_merge_it_finishes_with_that_commit(
            self, gate: Gate) -> None:
        gate.change({**GOVERNED, **OLD_MANIFEST})
        env = _with_manifest(gate)
        assert gate.run("--gov", timeout=UNTIL_HELD, env=env).returncode == 0
        shown = gate.at_origin()
        assert gate.owner.approve(shown).returncode == 0
        gate.lab.drain()
        assert gate.lab.dev() == shown
        done = gate.run("--gov", env=env)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert gate.record()["merged_sha"] == shown and gate.pending() is None

    def test_one_approval_carries_over_a_rebase_with_the_manifest_step_on(self, gate: Gate) -> None:
        gate.change({**GOVERNED, **OLD_MANIFEST})
        env = _with_manifest(gate)
        assert gate.run("--gov", timeout=UNTIL_HELD, env=env).returncode == 0
        shown = gate.at_origin()
        gate.move_dev({"docs/other.md": "theirs\n"})
        assert gate.owner.approve(shown).returncode == 0
        gate.lab.drain()
        done = gate.run("--gov", env=env)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert len(gate.lab.approvals()) == 1, "the owner was asked once"


class TestWhatOriginSTrunkAlreadyHolds:
    def test_run_again_after_the_merge_it_is_not_refused_as_touching_nothing_governed(
            self, gate: Gate) -> None:
        """Against a trunk that holds it, the branch changes nothing; that is not the
        same as a change no owner has to approve."""
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout=UNTIL_HELD).returncode == 0
        assert gate.owner.approve(tip).returncode == 0
        gate.lab.drain()
        gate.agent.git("fetch", "--quiet", "origin")
        done = gate.run("--gov")
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert gate.record()["merged_sha"] == tip and gate.pending() is None

    def test_run_again_after_the_trunk_moved_past_the_merge_it_records_its_own_commit(
            self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout=UNTIL_HELD).returncode == 0
        assert gate.owner.approve(tip).returncode == 0
        gate.lab.drain()
        on_github = gate.on_github()[f"refs/heads/{BRANCH}"]
        later = gate.move_dev({"docs/other.md": "somebody else's, later\n"})
        said = gate.tmp / "tracker-said.txt"
        tracker = gate.tmp / "tracker"
        tracker.write_text(f'#!/usr/bin/env bash\necho "$*" >> "{said}"\n')
        tracker.chmod(0o755)
        done = gate.run("--gov", "--tracker-id", "WI-some-item", env={"AUTOPR_TRACKER_CMD": str(tracker)})
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert gate.record()["merged_sha"] == tip
        assert tip[:12] in said.read_text() and later[:12] not in said.read_text()
        assert gate.on_github()[f"refs/heads/{BRANCH}"] == on_github == tip
        assert "📤 Pushing" not in out

    def test_the_worker_s_word_replaced_by_a_later_one_does_not_leave_the_gate_file_stuck(
            self, gate: Gate) -> None:
        """The result ref keeps the last word on a name. Somebody pushes onto the branch
        after the merge and the worker judges that: the word about the merged commit is
        gone. This checkout's record of what it pushed still says how it got there."""
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout=UNTIL_HELD).returncode == 0
        assert gate.owner.approve(tip).returncode == 0
        gate.lab.drain()
        worker.leave_result(gate.lab.config(), BRANCH, "9" * 40, worker.Outcome("red", "a later push"))
        done = gate.run("--gov")
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert gate.record()["merged_sha"] == tip and gate.pending() is None

    def test_in_a_checkout_with_no_record_of_the_push_the_worker_s_word_is_enough(
            self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout=UNTIL_HELD).returncode == 0
        assert gate.owner.approve(tip).returncode == 0
        gate.lab.drain()
        (gate.agent.path / ".git" / "AUTOPR_GATE_PUSHED").unlink()
        done = gate.run("--gov")
        assert done.returncode == 0 and gate.state() == "merged", done.stdout + done.stderr
        assert gate.record()["merged_sha"] == tip

    def test_the_worker_s_word_about_another_commit_does_not_speak_for_this_one(
            self, gate: Gate) -> None:
        """A name used again, at a trunk that has moved on: the worker's last word on
        the name is "merged", and it is about the old branch's commit."""
        gate.change(CODE)
        assert gate.run().returncode == 0
        gate.move_dev({"docs/other.md": "theirs\n"})
        gate.agent.start(BRANCH)
        (gate.agent.path / "src" / "app.py").write_text("print('new work, not committed')\n")
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "failed_gate_no_changes"
        assert BRANCH in gate.local_branches()

    def test_a_name_used_again_does_not_inherit_the_old_branch_s_merge(self, gate: Gate) -> None:
        """After the cleanup the record of the old branch's pushes is gone with it."""
        gate.change(CODE)
        assert gate.run().returncode == 0
        gitio.git(gate.lab.bare, "update-ref", "-d", f"refs/results/heads/{BRANCH}")
        gate.agent.start(BRANCH)
        (gate.agent.path / "src" / "app.py").write_text("print('new work, not committed')\n")
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "failed_gate_no_changes"
        assert BRANCH in gate.local_branches()

    def test_a_branch_with_no_commit_of_its_own_is_not_called_merged(self, gate: Gate) -> None:
        """The work was left uncommitted."""
        gate.agent.start(BRANCH)
        (gate.agent.path / "src" / "app.py").write_text("print('not committed')\n")
        said = gate.tmp / "tracker-said.txt"
        tracker = gate.tmp / "tracker"
        tracker.write_text(f'#!/usr/bin/env bash\necho "$*" >> "{said}"\n')
        tracker.chmod(0o755)
        done = gate.run("--tracker-id", "WI-some-item", env={"AUTOPR_TRACKER_CMD": str(tracker)})
        assert done.returncode == 1 and gate.state() == "failed_gate_no_changes"
        assert BRANCH in gate.local_branches() and not said.exists()
        assert (gate.agent.path / "src" / "app.py").read_text() == "print('not committed')\n"


class TestNothingThisCheckoutDidNotPutThereIsReplacedOrRemoved:
    def _another_clone_pushes(self, gate: Gate, files: dict[str, str | None], base: str) -> str:
        """Another agent's clone puts a commit of its own on origin's branch."""
        other = gate.lab.clone("agent-b")
        other.git("fetch", "--quiet", "origin")
        other.git("checkout", "--quiet", "-B", BRANCH, base)
        tip = other.commit(files, "another clone's commit")
        assert other.push(f"HEAD:refs/heads/{BRANCH}", force=True).returncode == 0
        return tip

    def test_a_branch_at_origin_that_another_clone_pushed_is_not_overwritten(self, gate: Gate) -> None:
        theirs = self._another_clone_pushes(gate, {"theirs.txt": "theirs\n"}, "origin/dev")
        gate.lab.plan(steps={"lint": 0, "pytest": 1})
        gate.lab.drain()
        gate.lab.plan()
        gate.change(CODE)
        done = gate.run()
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "push_rejected_diverged", out
        assert gate.at_origin() == theirs and "did not push" in out

    def test_this_checkout_s_own_earlier_push_is_replaced(self, gate: Gate) -> None:
        gate.change(CODE)
        gate.lab.plan(steps={"lint": 0, "pytest": 1})
        assert gate.run().returncode == 1
        gate.lab.plan()
        gate.agent.git("commit", "--quiet", "--amend", "-m", "the same change, reworded")
        amended = gate.agent.sha()
        done = gate.run()
        assert done.returncode == 0 and gate.lab.dev() == amended, done.stdout + done.stderr
        assert "this checkout's earlier push: it is replaced" in done.stdout

    def test_a_branch_that_moves_between_the_look_and_the_push_is_not_overwritten(
            self, gate: Gate) -> None:
        """This checkout's earlier push is at origin; another clone replaces it in the
        moment between this run's look at origin and its push. The push holds only if
        the branch is still where the look found it."""
        gate.change(CODE)
        gate.lab.plan(steps={"lint": 0, "pytest": 1})
        assert gate.run().returncode == 1
        gate.lab.plan()
        gate.agent.git("commit", "--quiet", "--amend", "-m", "the same change, reworded")
        other = gate.lab.clone("agent-b")
        other.git("checkout", "--quiet", "-B", BRANCH, "origin/dev")
        theirs = other.commit({"theirs.txt": "theirs\n"}, "another clone's commit")
        real = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
        moved = gate.tmp / "moved-once"
        shim = gate.bindir / "git"
        shim.write_text(
            "#!/usr/bin/env bash\n"
            f'if [[ "$*" == *"push --quiet --force"*" origin "*":refs/heads/{BRANCH}" && ! -e "{moved}" ]]; then\n'
            f'  : > "{moved}"\n'
            f'  {real} -C "{other.path}" push --quiet origin ":refs/heads/{BRANCH}" >/dev/null 2>&1\n'
            f'  {real} -C "{other.path}" push --quiet origin "HEAD:refs/heads/{BRANCH}" >/dev/null 2>&1\n'
            f'fi\nexec {real} "$@"\n')
        shim.chmod(0o755)
        done = gate.run(worker=False, timeout="3",
                        env={lab_config.PUSHER_VARIABLE: "agent-a"})
        out = done.stdout + done.stderr
        assert moved.exists(), out
        assert done.returncode == 1 and gate.state() == "gate_push_refused", out
        assert gate.at_origin() == theirs

    def test_origin_s_branch_is_not_removed_once_somebody_has_pushed_onto_it(self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout=UNTIL_HELD).returncode == 0
        assert gate.owner.approve(tip).returncode == 0
        gate.lab.drain()
        newer = self._another_clone_pushes(gate, {"more.txt": "more\n"}, f"origin/{BRANCH}")
        done = gate.run("gov-cleanup", BRANCH, worker=False)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert gate.at_origin() == newer, "their commit is still where they pushed it"
        assert "origin's branch" in out and "is left" in out

    def test_a_branch_on_github_that_somebody_pushed_onto_is_not_removed_by_the_sweep(
            self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", during=approve_when_held()).returncode == 0
        gitio.git(gate.github, "update-ref", "refs/heads/dev", tip)      # the sync published it
        scratch = gate.lab.clone(None)
        scratch.git("fetch", "--quiet", str(gate.github), f"refs/heads/{BRANCH}")
        scratch.git("checkout", "--quiet", "--detach", "FETCH_HEAD")
        newer = scratch.commit({"review-fix.txt": "pushed on GitHub\n"}, "pushed onto the branch on GitHub")
        scratch.git("push", "--quiet", str(gate.github), f"HEAD:refs/heads/{BRANCH}")
        gate.change(CODE, branch="someone/feat/next")
        assert gate.run().returncode == 0
        assert gate.on_github()[f"refs/heads/{BRANCH}"] == newer
        assert (gate.agent.path / ".git" / "AUTOPR_GATE_ON_GITHUB").read_text() == "", (
            "at another commit it is no longer this checkout's to remove")

    def test_a_branch_on_github_whose_removal_failed_is_tried_again_next_time(self, gate: Gate) -> None:
        """A removal GitHub refused is not a branch that is gone: it stays on the list."""
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", during=approve_when_held()).returncode == 0
        gitio.git(gate.github, "update-ref", "refs/heads/dev", tip)      # the sync published it
        listed = gate.agent.path / ".git" / "AUTOPR_GATE_ON_GITHUB"
        real = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
        shim = gate.bindir / "git"
        shim.write_text("#!/usr/bin/env bash\n"
                        f'if [[ "$*" == *" github :refs/heads/{BRANCH}" ]]; then exit 1; fi\n'
                        f'exec {real} "$@"\n')
        shim.chmod(0o755)
        gate.change(CODE, branch="someone/feat/next")
        assert gate.run().returncode == 0
        assert gate.on_github()[f"refs/heads/{BRANCH}"] == tip
        assert listed.read_text().split() == [BRANCH, tip]
        shim.unlink()
        gate.change({"src/more.py": "z = 3\n"}, branch="someone/feat/after")
        assert gate.run().returncode == 0
        assert f"refs/heads/{BRANCH}" not in gate.on_github() and listed.read_text() == ""

    def test_the_sweep_sends_nothing_to_a_push_address_that_is_not_github_s(self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", during=approve_when_held()).returncode == 0
        gitio.git(gate.github, "update-ref", "refs/heads/dev", tip)      # the sync published it
        gate.agent.git("remote", "set-url", "--push", "github", "git@example.invalid:elsewhere.git")
        real = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
        seen = gate.tmp / "pushes-to-github"
        shim = gate.bindir / "git"
        shim.write_text("#!/usr/bin/env bash\n"
                        f'if [[ "$*" == *" push "*" github "* ]]; then echo "$*" >> "{seen}"; fi\n'
                        f'exec {real} "$@"\n')
        shim.chmod(0o755)
        gate.change(CODE, branch="someone/feat/next")
        assert gate.run().returncode == 0
        assert not seen.exists(), seen.read_text()
        assert gate.on_github()[f"refs/heads/{BRANCH}"] == tip

    def test_a_branch_on_github_this_checkout_never_put_there_is_not_replaced(self, gate: Gate) -> None:
        scratch = gate.lab.clone(None)
        theirs = scratch.commit({"x.txt": "x\n"}, "somebody's branch of the same name")
        scratch.git("push", "--quiet", str(gate.github), f"HEAD:refs/heads/{BRANCH}")
        gate.change(GOVERNED)
        done = gate.run("--gov", timeout=UNTIL_HELD)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "governance_pending", out
        assert gate.on_github()[f"refs/heads/{BRANCH}"] == theirs
        assert "git diff origin/dev...FETCH_HEAD" in out
        assert [c for c in gate.asked_github() if c["method"] == "POST"] == []

    def test_nothing_goes_to_a_push_address_that_is_not_github_s(self, gate: Gate) -> None:
        """A remote can name one address to fetch from and another to push to, and the
        token goes where the push goes."""
        before = gate.on_github()
        gate.change(GOVERNED)
        gate.agent.git("remote", "set-url", "--push", "github", "git@example.invalid:elsewhere.git")
        done = gate.run("--gov", timeout=UNTIL_HELD)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "governance_pending", out
        assert "pushes to an address that is not GitHub's" in out
        assert gate.on_github() == before and gate.asked_github() == []


class TestTheWorkerSWordIsWaitedForAndNotMissed:
    def test_a_result_that_could_not_be_fetched_once_is_fetched_again(self, gate: Gate) -> None:
        """The first fetch of the result fails. The result is still there the next
        time the run looks, and the run must not have passed it over."""
        tip = gate.change(CODE)
        counter = gate.tmp / "failed-once"
        real = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
        shim = gate.bindir / "git"
        shim.write_text(
            "#!/usr/bin/env bash\n"
            f'if [[ "$*" == *"refs/results/heads/"*":refs/autopr/gate-result"* && ! -e "{counter}" ]]; then\n'
            f'  : > "{counter}"; exit 128\nfi\nexec {real} "$@"\n')
        shim.chmod(0o755)
        done = gate.run(timeout="20")
        out = done.stdout + done.stderr
        assert counter.exists(), "the fetch did fail once"
        assert done.returncode == 0 and gate.state() == "merged" and gate.lab.dev() == tip, out

    def test_a_word_that_could_not_be_read_is_not_taken_for_a_branch_somebody_moved(
            self, gate: Gate) -> None:
        """The worker has merged the commit and its branch at origin is gone. The run's
        read of the worker's word fails twice: once in the look that still saw the
        branch, once in the look that no longer does. The word is about this commit: it
        is read on the look after, not given up as a branch somebody moved."""
        tip = gate.change(CODE)
        failures = gate.tmp / "failed-reads"
        real = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
        shim = gate.bindir / "git"
        shim.write_text(
            "#!/usr/bin/env bash\n"
            'if [[ "$*" == *"refs/results/heads/"*":refs/autopr/gate-result"* ]] '
            f'&& [[ $(wc -l < "{failures}" 2>/dev/null || echo 0) -lt 2 ]]; then\n'
            f'  echo failed >> "{failures}"\n'
            f'  {real} -C "{gate.lab.bare}" update-ref -d "refs/heads/{BRANCH}"\n'
            f'  exit 128\nfi\nexec {real} "$@"\n')
        shim.chmod(0o755)
        done = gate.run(timeout="20")
        out = done.stdout + done.stderr
        assert failures.read_text().count("failed") == 2, "the read did fail twice"
        assert done.returncode == 0 and gate.state() == "merged" and gate.lab.dev() == tip, out

    def test_a_branch_somebody_else_moved_at_origin_ends_the_wait(self, gate: Gate) -> None:
        """The worker leaves no result for a commit that is no longer the branch's tip.
        Waiting for one until the deadline, and then calling it still queued, was wrong."""
        gate.change(CODE)
        moved: list[str] = []

        def another_clone_takes_the_name(g: Gate) -> None:
            if not moved and g.lab.queue():
                other = g.lab.clone("agent-b")
                other.git("checkout", "--quiet", "-B", BRANCH, "origin/dev")
                moved.append(other.commit({"theirs.txt": "theirs\n"}, "another clone's commit"))
                assert other.push(f"HEAD:refs/heads/{BRANCH}", force=True).returncode == 0
                g.lab.plan(steps={"lint": 0, "pytest": 1})

        started = time.monotonic()
        done = gate.run(during=another_clone_takes_the_name, timeout="60")
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "gate_superseded", out
        assert time.monotonic() - started < 40 and "still queued" not in out
        assert gate.at_origin() == moved[0]

    def test_the_run_has_one_deadline_however_many_rounds_it_takes(self, gate: Gate) -> None:
        gate.change(CODE)
        count = [0]

        def always(g: Gate) -> None:
            if g.lab.queue():
                count[0] += 1
                g.move_dev({f"docs/other-{count[0]}.md": "theirs\n"})
                time.sleep(1.0)

        started = time.monotonic()
        done = gate.run(during=always, timeout="5", env={"AUTOPR_GATE_MAX_STALE": "500"})
        assert done.returncode == 2 and gate.state() == "gate_timeout", done.stdout + done.stderr
        assert time.monotonic() - started < 40

    def test_a_trunk_that_moves_during_the_worker_s_run_is_answered_like_any_stale(
            self, gate: Gate) -> None:
        other = gate.lab.clone(None)
        other.git("checkout", "--quiet", "-B", "dev", "origin/dev")
        moved = other.commit({"docs/other.md": "theirs\n"}, "merged while the run was under way")
        gitio.git(gate.lab.bare, "fetch", "--quiet", str(other.path), "+refs/heads/dev:refs/test/moved")
        gate.lab.plan(move_trunk_to=moved)
        gate.change(CODE)
        done = gate.run()
        out = done.stdout + done.stderr
        assert "origin's worker: stale-after-run" in out, out
        assert done.returncode == 0 and gate.state() == "merged"
        assert gitio.is_ancestor(gate.lab.bare, moved, gate.lab.dev())

    def test_a_time_limit_that_is_no_number_is_refused_before_anything(self, gate: Gate) -> None:
        tip = gate.change(CODE)
        done = gate.run(timeout="10m")
        assert done.returncode == 1 and gate.state() == "failed_gate_usage"
        assert gate.at_origin() == "" and gate.agent.sha() == tip

    def test_an_origin_that_stops_answering_during_the_wait_is_said_with_the_reason(
            self, gate: Gate) -> None:
        gate.change(CODE)
        home = gate.agent.git("remote", "get-url", "origin").stdout.strip()

        def origin_goes_away(g: Gate) -> None:
            if g.at_origin():
                g.agent.git("remote", "set-url", "origin", str(g.tmp / "nowhere.git"))

        gate.lab.plan(machine_failure=True)         # whatever the worker says is not heard
        done = gate.run(during=origin_goes_away, timeout="4")
        gate.agent.git("remote", "set-url", "origin", home)
        out = done.stdout + done.stderr
        assert done.returncode == 2 and gate.state() == "gate_timeout", out
        assert "origin is not answering (git exited" in out

    def test_an_origin_that_does_not_answer_is_said_with_the_reason(self, gate: Gate) -> None:
        gate.change(CODE)
        gate.agent.git("remote", "set-url", "origin", str(gate.tmp / "nowhere.git"))
        done = gate.run()
        assert "origin could not be reached (git exited" in done.stdout


class TestEndingsOfTheWorkerThatMergeNothing:
    def _the_worker_says(self, gate: Gate, state: str, detail: str) -> subprocess.CompletedProcess[str]:
        """The worker's word on the pushed tip is ``state``, left as the worker leaves it."""
        said: list[str] = []

        def say(g: Gate) -> None:
            if not said and g.lab.queue():
                for entry in (g.lab.state / "queue").iterdir():
                    entry.unlink()
                tip = g.lab.ref(f"refs/heads/{BRANCH}")
                worker.leave_result(g.lab.config(), BRANCH, tip, worker.Outcome(state, detail))
                said.append(tip)

        return gate.run(during=say)

    def test_the_scheduled_run_gate_refusing_at_origin(self, gate: Gate) -> None:
        before = gate.lab.dev()
        gate.change(CODE)
        gate.lab.gate({"exit": 3, "say": "scheduled gate: BLOCKED: pytest-full is red"})
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "blocked_scheduled_red", done.stdout
        assert gate.lab.dev() == before and BRANCH in gate.local_branches()

    def test_a_change_the_worker_refuses(self, gate: Gate) -> None:
        before = gate.lab.dev()
        gate.change(CODE)
        done = self._the_worker_says(gate, "refused", "a path it will not pass to a run")
        assert done.returncode == 1 and gate.state() == "gate_refused", done.stdout
        assert "a path it will not pass to a run" in done.stdout
        assert gate.lab.dev() == before and BRANCH in gate.local_branches()

    def test_a_word_this_script_does_not_know_is_not_a_merge(self, gate: Gate) -> None:
        gate.change(CODE)
        done = self._the_worker_says(gate, "something-new", "a later worker's ending")
        assert done.returncode == 1 and gate.state() == "gate_refused"


class TestATrunkThatCameToHoldTheCommitsAnotherWay:
    def test_the_worker_s_already_merged_ends_the_run_as_such(self, gate: Gate) -> None:
        gate.change(CODE)
        said: list[str] = []

        def the_trunk_takes_it_first(g: Gate) -> None:
            if not said and g.lab.queue():
                for entry in (g.lab.state / "queue").iterdir():
                    entry.unlink()
                tip = g.lab.ref(f"refs/heads/{BRANCH}")
                gitio.git(g.lab.bare, "update-ref", "refs/heads/dev", tip)
                worker.leave_result(g.lab.config(), BRANCH, tip,
                                    worker.Outcome("already-merged", "the trunk holds it"))
                said.append(tip)

        done = gate.run(during=the_trunk_takes_it_first)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "already_merged", out
        assert gate.record()["merged_sha"] == said[0] and gate.local_branches() == ["dev"]


def test_the_files_that_decide_a_merge_here_are_governed() -> None:
    """``auto-pr`` is a governance file, and so is what it sources to decide where a
    change goes and when it is merged."""
    from hglab import codeowners  # the harness, imported above, put it on the path
    libs = ["scripts/lib/autopr-gate.sh", "scripts/lib/forge-remote.sh"]
    text = (AUTO_PR.parent.parent / "CODEOWNERS").read_text()
    assert sorted(codeowners.governed(libs, text)) == libs


class TestAutoPrSOwnChecksBeforeThePush:
    def test_a_red_scheduled_run_stops_the_run_before_anything_is_pushed(self, gate: Gate) -> None:
        """The same gate a pull request is held to, asked by auto-pr itself."""
        gate.lab.publish_verdict("failed", red=("pytest-full",))
        tip = gate.change(CODE)
        gate.agent.git("fetch", "--quiet", "origin", "+refs/heads/badges:refs/remotes/origin/badges")
        done = gate.run()
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "blocked_scheduled_red", out
        assert gate.at_origin() == "" and gate.lab.queue() == [] and gate.agent.sha() == tip

    def test_a_tracker_sync_that_starts_after_the_first_look_stops_it_too(self, gate: Gate) -> None:
        """The tracker's sync is looked for twice: at the start, and again once the gate
        file is up, since a sync can start in between."""
        tip = gate.change(CODE)
        marker = gate.agent.path / ".git" / "TRACKER_SYNC_PENDING"
        real = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
        shim = gate.bindir / "git"
        # The sync "starts" when the run lists the branch's changed files, which is
        # after its first look for a sync and before its second.
        shim.write_text(
            "#!/usr/bin/env bash\n"
            f'if [[ "$*" == *"diff -z --name-only --no-renames"* && ! -e "{marker}" ]]; then\n'
            f'  echo "tracker sync $$" > "{marker}"\n'
            f'  ( flock --exclusive 9; sleep 20 ) 9>>"{marker}" >/dev/null 2>&1 &\n'
            "  sleep 0.5\nfi\n"
            f'exec {real} "$@"\n')
        shim.chmod(0o755)
        done = gate.run()
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "failed_tracker_sync_pending", out
        assert gate.at_origin() == "" and gate.agent.sha() == tip


class TestTheGateFileOutlivesEveryExitWhileAChangeIsHeld:
    def _held(self, gate: Gate) -> str:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout=UNTIL_HELD).returncode == 0
        assert gate.pending() == f"gate-held:{BRANCH}"
        return tip

    def test_a_run_made_again_that_cannot_reach_origin(self, gate: Gate) -> None:
        self._held(gate)
        home = gate.agent.git("remote", "get-url", "origin").stdout.strip()
        gate.agent.git("remote", "set-url", "origin", str(gate.tmp / "nowhere.git"))
        done = gate.run("--gov")
        assert done.returncode == 1 and gate.state() == "failed_gate_unreachable"
        assert gate.pending() == f"gate-held:{BRANCH}"
        gate.agent.git("remote", "set-url", "origin", home)

    def test_a_run_that_is_killed_while_it_waits_for_the_approval(self, gate: Gate) -> None:
        gate.change(GOVERNED)
        killed: list[bool] = []

        def kill_once_the_owner_was_told(g: Gate) -> None:
            if not killed and g.pending() == f"gate-held:{BRANCH}":
                subprocess.run(["pkill", "-TERM", "-f", "auto-pr --foreground --timeout 41"], check=False)
                killed.append(True)

        done = gate.run("--gov", timeout="41", during=kill_once_the_owner_was_told)
        assert killed and done.returncode != 0
        assert gate.state() == "terminated_sigterm"
        assert gate.pending() == f"gate-held:{BRANCH}"

    def test_a_detached_run_made_again_that_cannot_reach_origin(self, gate: Gate) -> None:
        """Detached is how an agent runs it, and the detached start writes the gate
        file before the watcher looks at anything."""
        self._held(gate)
        home = gate.agent.git("remote", "get-url", "origin").stdout.strip()
        gate.agent.git("remote", "set-url", "origin", str(gate.tmp / "nowhere.git"))
        assert gate.run("--gov", mode="--detach").returncode == 0
        assert gate.pending() == f"gate-held:{BRANCH}"
        waited = gate.run("wait", "30")
        assert "Watcher finished: failed_gate_unreachable (exit 1)" in waited.stdout + waited.stderr
        assert gate.pending() == f"gate-held:{BRANCH}"
        gate.agent.git("remote", "set-url", "origin", home)

    def test_gov_cleanup_with_nothing_named(self, gate: Gate) -> None:
        self._held(gate)
        done = gate.run("gov-cleanup")
        assert done.returncode == 1 and gate.state() == "failed_usage"
        assert gate.pending() == f"gate-held:{BRANCH}" and "CONVERGENCE VIOLATION" not in done.stderr

    @pytest.mark.parametrize("named", ["dev", "someone/feat/unrelated"])
    def test_gov_cleanup_of_a_branch_that_is_merely_in_dev(self, gate: Gate, named: str) -> None:
        """Ancestry alone would let any branch that is in dev be "cleaned up", and the
        gate file of the change that is really waiting go with it."""
        self._held(gate)
        gate.agent.git("branch", "--quiet", "--force", "dev", "origin/dev")
        gate.agent.git("branch", "--quiet", "--force", "someone/feat/unrelated", "origin/dev")
        done = gate.run("gov-cleanup", named)
        assert done.returncode == 1 and gate.state() == "failed_not_merged", done.stdout
        assert gate.pending() == f"gate-held:{BRANCH}"
        assert named in gate.local_branches() and gate.lab.result(BRANCH)["state"] == "awaiting-approval"

    def test_a_change_withdrawn_at_origin_releases_it(self, gate: Gate) -> None:
        """A held change that will not be merged: its branch is deleted at origin, and
        then nothing waits for anybody. Without this the file would stay for ever."""
        tip = self._held(gate)
        assert gate.on_github()[f"refs/heads/{BRANCH}"] == tip
        still = gate.run("gov-cleanup", BRANCH)
        assert still.returncode == 1 and gate.state() == "failed_not_merged"
        assert "git push origin --delete" in still.stdout and gate.pending() == f"gate-held:{BRANCH}"
        assert gate.agent.git("push", "--quiet", "origin", "--delete", BRANCH).returncode == 0
        done = gate.run("gov-cleanup", BRANCH)
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "gov_withdrawn", out
        assert gate.pending() is None and BRANCH in gate.local_branches()
        assert f"refs/heads/{BRANCH}" not in gate.on_github(), "what was put there for reading is removed"
        assert (gate.agent.path / ".git" / "AUTOPR_GATE_ON_GITHUB").read_text() == ""

    def test_an_origin_that_does_not_answer_is_not_an_origin_without_the_branch(
            self, gate: Gate) -> None:
        self._held(gate)
        home = gate.agent.git("remote", "get-url", "origin").stdout.strip()
        gate.agent.git("remote", "set-url", "origin", str(gate.tmp / "nowhere.git"))
        done = gate.run("gov-cleanup", BRANCH)
        gate.agent.git("remote", "set-url", "origin", home)
        assert done.returncode == 1 and gate.state() == "failed_not_merged"
        assert gate.pending() == f"gate-held:{BRANCH}"

    def test_a_run_for_another_branch_does_not_start_over_it(self, gate: Gate) -> None:
        self._held(gate)
        tip = gate.change(CODE, branch="someone/feat/next")
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "failed_gate_held_elsewhere"
        assert gate.pending() == f"gate-held:{BRANCH}"
        assert gate.at_origin("someone/feat/next") == "" and gate.agent.sha() == tip


class TestTheOwnerIsShownTheRightThing:
    def test_another_branch_s_pull_request_is_not_taken_for_this_one(self, gate: Gate) -> None:
        """The lookup matches a branch name by its beginning."""
        gate.change(GOVERNED)
        open_for_another = json.dumps([{"number": 77, "head": {"ref": BRANCH + "-part-two", "sha": "f" * 40}}])
        done = gate.run("--gov", timeout=UNTIL_HELD, answers=[
            {"match": "POST", "code": 201, "body": json.dumps({"number": 55})},
            {"match": "GET", "code": 200, "body": open_for_another}])
        assert "pull/55" in done.stdout and "pull/77" not in done.stdout
        assert len([c for c in gate.asked_github() if c["method"] == "POST"]) == 1

    def test_this_branch_s_open_pull_request_is_used_again(self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        mine = json.dumps([{"number": 77, "head": {"ref": BRANCH, "sha": tip}}])
        done = gate.run("--gov", timeout=UNTIL_HELD, answers=[{"match": "GET", "code": 200, "body": mine}])
        assert "pull/77" in done.stdout
        assert [c for c in gate.asked_github() if c["method"] == "POST"] == []

    def test_a_repository_with_no_drafts_gets_an_ordinary_pull_request_with_the_same_words(
            self, gate: Gate) -> None:
        gate.change(GOVERNED)
        (gate.bindir / "curl").rename(gate.bindir / "curl.harness")
        (gate.bindir / "curl").write_text(
            "#!/usr/bin/env bash\n"
            'case "$*" in *\'"draft": true\'*) export CURL_FIXTURES="$CURL_FIXTURES_NO_DRAFT" ;; esac\n'
            'exec "$(dirname "$0")/curl.harness" "$@"\n')
        (gate.bindir / "curl").chmod(0o755)
        refused = [{"match": "POST", "code": 422, "body": json.dumps({"message": "Draft pull requests are not supported"})},
                   {"match": "GET", "code": 200, "body": "[]"}]
        done = gate.run("--gov", timeout=UNTIL_HELD, env={"CURL_FIXTURES_NO_DRAFT": json.dumps(refused)})
        posts = [json.loads(c["data"]) for c in gate.asked_github() if c["method"] == "POST"]
        assert [p.get("draft", False) for p in posts] == [True, False], posts
        assert posts[1]["body"].startswith("**For reading only: do not merge this pull request.**")
        assert "pull/55" in done.stdout

    def test_after_a_rebase_that_the_approval_does_not_cover_the_owner_is_shown_the_new_commit(
            self, gate: Gate) -> None:
        """The trunk changes a file the change touches too, in another place. The rebase
        is clean, the change against the trunk is no longer the one approved, and the
        worker holds the new commit: the owner is told again, of that commit."""
        body = "".join(f"line {n}\n" for n in range(1, 21))
        gate.move_dev({"GOVERNED.md": body})
        tip = gate.change({"GOVERNED.md": body.replace("line 2\n", "line 2, changed by this branch\n")})
        steps: list[str] = []

        def the_trunk_moves_then_the_owner_approves_each(g: Gate) -> None:
            if not g.lab.ref(f"refs/results/heads/{BRANCH}"):
                return
            result = g.lab.result(BRANCH)
            if result["state"] != "awaiting-approval" or result["tip"] in steps:
                return
            if not steps:
                g.move_dev({"GOVERNED.md": body.replace("line 19\n", "line 19, changed on the trunk\n")})
            steps.append(result["tip"])
            assert g.owner.approve(result["tip"]).returncode == 0

        done = gate.run("--gov", during=the_trunk_moves_then_the_owner_approves_each, timeout="60")
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert len(steps) == 2 and steps[0] == tip and steps[1] == gate.lab.dev()
        assert out.count("holds it for the owner's approval") == 2
        assert gate.on_github()[f"refs/heads/{BRANCH}"] == steps[1]

    def test_a_governed_path_whose_name_is_not_ascii_is_seen_as_governed(self, gate: Gate) -> None:
        gate.change({"gov/naïve.md": "rules\n"})
        done = gate.run("--gov", timeout=UNTIL_HELD)
        assert gate.state() == "governance_pending", done.stdout + done.stderr

    def test_a_github_that_does_not_answer_does_not_hold_the_run_past_its_time(self, gate: Gate) -> None:
        gate.change(GOVERNED)
        real = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
        shim = gate.bindir / "git"
        shim.write_text("#!/usr/bin/env bash\n"
                        'if [[ "$*" == *" push "*" github "* ]]; then sleep 60; fi\n'
                        f'exec {real} "$@"\n')
        shim.chmod(0o755)
        started = time.monotonic()
        done = gate.run("--gov", timeout="4", env={"HG_GIT_NET_TIMEOUT": "2"})
        out = done.stdout + done.stderr
        assert gate.state() == "governance_pending", out
        assert time.monotonic() - started < 30 and "git diff origin/dev...FETCH_HEAD" in out


class TestAChangeToThePipelineOnGitHub:
    def test_gov_is_not_refused_for_it(self, gate: Gate) -> None:
        gate.change(PIPELINE)
        done = gate.run("--gov", "--title", "the pipeline")
        assert done.returncode == 0 and gate.state() == "governance_pending", done.stdout + done.stderr

    def test_while_github_lacks_what_origin_has_no_pull_request_is_opened(self, gate: Gate) -> None:
        """Merged on GitHub, a pull request brings whatever its branch holds, and that
        would be more than this change."""
        gate.move_dev({"docs/not-on-github-yet.md": "merged at origin, not published\n"})
        gate.change(PIPELINE)
        done = gate.run()
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "failed_gate_fallback", out
        assert "would carry commits that are not this change" in out
        assert [c for c in gate.asked_github() if c["method"] == "POST"] == []
        assert f"refs/heads/{BRANCH}" not in gate.on_github()

    def test_a_pull_request_that_could_not_be_opened_is_a_failure_not_a_wait(self, gate: Gate) -> None:
        gate.change(PIPELINE)
        done = gate.run(answers=[{"match": "POST", "code": 500, "body": "{}"},
                                 {"match": "GET", "code": 200, "body": "[]"}])
        assert done.returncode == 1 and gate.state() == "failed_gate_fallback", done.stdout
        assert gate.pending() is None

    def _merged_on_github(self, gate: Gate) -> list[dict[str, Any]]:
        body = json.dumps({"merged": True, "head": {"ref": BRANCH}, "base": {"ref": "dev"}})
        return [{"match": "GET", "code": 200, "body": body}]

    def test_gov_cleanup_by_number_after_a_merge_there_that_gave_the_commit_a_new_id(
            self, gate: Gate) -> None:
        """A rebase merge is what the merge scripts try first. The change is in
        origin's dev under another id, and comparing ids would never see it."""
        gate.change(PIPELINE)
        assert gate.run().returncode == 0 and gate.pending() == f"gate-held:{BRANCH}"
        not_yet = gate.run("gov-cleanup", "55", answers=self._merged_on_github(gate))
        assert not_yet.returncode == 1 and gate.state() == "failed_not_merged"
        assert "does not hold it yet" in not_yet.stdout and gate.pending() == f"gate-held:{BRANCH}"
        gate.move_dev({"docs/other.md": "theirs\n"})
        home = gate.lab.clone(None)                 # the merge, brought to origin under a new id
        home.git("checkout", "--quiet", "-B", "dev", "origin/dev")
        home.git("fetch", "--quiet", str(gate.agent.path), BRANCH)
        home.git("cherry-pick", "FETCH_HEAD")
        gate.lab.bring(home.path, "dev")
        done = gate.run("gov-cleanup", "55", answers=self._merged_on_github(gate))
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert gate.local_branches() == ["dev"] and gate.pending() is None

    def test_gov_cleanup_by_number_when_the_local_branch_is_gone_releases_the_gate_file(
            self, gate: Gate) -> None:
        gate.change(PIPELINE)
        assert gate.run().returncode == 0
        gate.agent.git("checkout", "--quiet", "dev")
        gate.agent.git("branch", "--quiet", "-D", BRANCH)
        done = gate.run("gov-cleanup", "55", answers=self._merged_on_github(gate))
        assert done.returncode == 0 and gate.state() == "merged", done.stdout + done.stderr
        assert gate.pending() is None

    def test_gov_cleanup_by_number_of_a_pull_request_that_is_not_merged(self, gate: Gate) -> None:
        gate.change(PIPELINE)
        assert gate.run().returncode == 0
        body = json.dumps({"merged": False, "head": {"ref": BRANCH}, "base": {"ref": "dev"}})
        done = gate.run("gov-cleanup", "55", answers=[{"match": "GET", "code": 200, "body": body}])
        assert done.returncode == 1 and gate.state() == "failed_not_merged"
        assert "is not merged on GitHub yet" in done.stdout
        assert gate.pending() == f"gate-held:{BRANCH}" and BRANCH in gate.local_branches()
        gate.agent.git("checkout", "--quiet", "dev")
        gate.agent.git("branch", "--quiet", "-D", BRANCH)
        gone = gate.run("gov-cleanup", "55", answers=[{"match": "GET", "code": 200, "body": body}])
        assert gone.returncode == 1 and gate.state() == "failed_not_merged"
        assert gate.pending() == f"gate-held:{BRANCH}", "a branch deleted by hand is not a merge"

    def test_gov_cleanup_by_number_of_a_pull_request_closed_without_a_merge(self, gate: Gate) -> None:
        gate.change(PIPELINE)
        assert gate.run().returncode == 0 and gate.pending() == f"gate-held:{BRANCH}"
        body = json.dumps({"merged": False, "state": "closed", "head": {"ref": BRANCH}, "base": {"ref": "dev"}})
        done = gate.run("gov-cleanup", "55", answers=[{"match": "GET", "code": 200, "body": body}])
        assert done.returncode == 1 and gate.state() == "closed_unmerged", done.stdout + done.stderr
        assert gate.pending() is None and BRANCH in gate.local_branches()

    def test_gov_cleanup_by_number_of_some_other_pull_request_leaves_this_change_s_gate_file(
            self, gate: Gate) -> None:
        gate.change(PIPELINE)
        assert gate.run().returncode == 0
        body = json.dumps({"merged": True, "head": {"ref": "someone/feat/long-gone"}, "base": {"ref": "dev"}})
        done = gate.run("gov-cleanup", "41", answers=[{"match": "GET", "code": 200, "body": body}])
        assert done.returncode == 0 and gate.state() == "merged", done.stdout + done.stderr
        assert "is about something else" in done.stdout
        assert gate.pending() == f"gate-held:{BRANCH}" and BRANCH in gate.local_branches()


class TestTheCleanupCannotChangeWhatWasDecided:
    def test_a_checkout_that_cannot_be_moved_to_dev_is_said_and_the_run_is_still_merged(
            self, gate: Gate) -> None:
        tip = gate.change(CODE)
        (gate.agent.path / "src" / "app.py").write_text("print('changed again, not committed')\n")
        done = gate.run()
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged" and gate.lab.dev() == tip, out
        assert "could not be moved to dev" in out and BRANCH in gate.local_branches()
        assert (gate.agent.path / "src" / "app.py").read_text() == "print('changed again, not committed')\n"

    def test_the_same_for_gov_cleanup(self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout=UNTIL_HELD).returncode == 0
        assert gate.owner.approve(tip).returncode == 0
        gate.lab.drain()
        (gate.agent.path / "GOVERNED.md").write_text("changed again, not committed\n")
        done = gate.run("gov-cleanup", BRANCH)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert "could not be moved to dev" in out

    def _git_that_fails_in_the_cleanup(self, gate: Gate) -> Path:
        """A git whose ``branch --show-current`` fails once the returned file exists and
        the gate file has been released: that is inside the cleanup, and nowhere else."""
        real = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
        armed = gate.tmp / "armed"
        shim = gate.bindir / "git"
        shim.write_text(
            "#!/usr/bin/env bash\n"
            f'if [[ "$*" == "branch --show-current" && -e "{armed}" '
            f'&& ! -e "{gate.agent.path}/.git/PR_PENDING" ]]; then exit 70; fi\n'
            f'exec {real} "$@"\n')
        shim.chmod(0o755)
        return armed

    def test_a_cleanup_that_fails_outright_after_gov_cleanup_saw_the_merge(self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout=UNTIL_HELD).returncode == 0
        assert gate.owner.approve(tip).returncode == 0
        gate.lab.drain()
        self._git_that_fails_in_the_cleanup(gate).touch()
        done = gate.run("gov-cleanup", BRANCH)
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "merged", out
        assert gate.pending() is None and "Ready for next auto-pr" in out

    def test_a_cleanup_that_fails_outright_after_the_run_saw_the_merge(self, gate: Gate) -> None:
        tip = gate.change(CODE)
        armed = self._git_that_fails_in_the_cleanup(gate)

        def arm_once_it_is_queued(g: Gate) -> None:
            if g.lab.queue():
                armed.touch()

        done = gate.run(during=arm_once_it_is_queued)
        out = done.stdout + done.stderr
        assert armed.exists()
        assert done.returncode == 0 and gate.state() == "merged" and gate.lab.dev() == tip, out
        assert gate.record()["merged_sha"] == tip and gate.pending() is None

    def test_a_checkout_with_no_local_dev_is_put_on_origin_s(self, gate: Gate) -> None:
        """With two remotes that both have a dev, a bare ``git checkout dev`` cannot choose."""
        gate.agent.git("fetch", "--quiet", "github")
        tip = gate.change(CODE)
        gate.agent.git("branch", "--quiet", "-D", "dev")
        done = gate.run()
        assert done.returncode == 0, done.stdout + done.stderr
        assert gate.agent.git("branch", "--show-current").stdout.strip() == "dev"
        assert gate.agent.sha() == tip and gate.local_branches() == ["dev"]


def test_with_a_pull_request_on_github_a_number_that_was_not_found_is_said_as_unknown(
        tmp_path: Path) -> None:
    """The tracker note of a merge through origin's gate says there was no pull request.
    Where there was one and its number is missing, that is another fact."""
    repo = fake_repo(tmp_path, "https://github.com/o/r.git")
    said = tmp_path / "tracker-said.txt"
    tracker = tmp_path / "tracker"
    tracker.write_text(f'#!/usr/bin/env bash\necho "$*" >> "{said}"\n')
    tracker.chmod(0o755)
    script = tmp_path / "call.sh"
    script.write_text(
        f'export AUTOPR_SOURCE_ONLY=1\nsource "{AUTO_PR}"\n'
        '_autopr_append_tracker_discussion "WI-x" "" "abcdef1234567890"\n')
    done, _ = run_script(script, repo, env={"AUTOPR_TRACKER_CMD": str(tracker)},
                         bindir=bindir_with_fakes(tmp_path))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Merged as PR #unknown, dev SHA abcdef123456." in said.read_text()


# ══ What a second independent review found, of the two-push replace ═════════
#
# A repository made with ``git init --shared`` refuses every forced push to a
# branch, so a replace at origin is a removal and then a push. Between the two
# origin has no branch. The review ran every way of failing in that gap against
# the real guard and worker; each test below is one of them.

REAL_GIT = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
PRE_PUSH = AUTO_PR.parent.parent / ".githooks" / "pre-push"
#: The two pushes of a replace, as a shim's test of its arguments.
REMOVAL = f'"$*" == "push --quiet --force-with-lease="*" origin :refs/heads/{BRANCH}"'
PLAIN_PUSH = f'"$*" == "push --quiet origin "*":refs/heads/{BRANCH}"'
NO_ANSWER = 'echo "fatal: Could not read from remote repository." >&2; exit 128'


def _shim(gate: Gate, body: str) -> Path:
    """A ``git`` that runs ``body`` first and then the real one."""
    shim = gate.bindir / "git"
    shim.write_text(f'#!/usr/bin/env bash\n{body}\nexec {REAL_GIT} "$@"\n')
    shim.chmod(0o755)
    return shim


def _held_signed(gate: Gate) -> str:
    """A governed, signed-off change, pushed and held for the owner, its draft on GitHub."""
    gate.agent.start(BRANCH)
    tip = gate.agent.commit(GOVERNED, "a change\n\nSigned-off-by: A Tester <tester@example.invalid>")
    done = gate.run("--gov", timeout=UNTIL_HELD)
    assert gate.state() == "governance_pending", done.stdout + done.stderr
    assert gate.at_origin() == tip and gate.pending() == f"gate-held:{BRANCH}"
    return tip


def _reworded(gate: Gate) -> str:
    """The same change as a new commit that the earlier one is no ancestor of."""
    gate.agent.git("commit", "--quiet", "--amend", "-s", "-m", "reworded")
    return gate.agent.sha()


def _approve_what_is_held(gate: Gate) -> None:
    """Approve what the worker holds, once origin's branch IS that commit: the word
    about a commit outlives the branch it was pushed as."""
    if not gate.lab.ref(f"refs/results/heads/{BRANCH}"):
        return
    result = gate.lab.result(BRANCH)
    if (result["state"] == "awaiting-approval" and result["tip"] == gate.at_origin()
            and not gate.lab.ref(f"refs/approvals/{result['tip']}")):
        assert gate.owner.approve(result["tip"]).returncode == 0


def _replacing(gate: Gate) -> str:
    record = gate.agent.path / ".git" / "AUTOPR_GATE_REPLACING"
    return record.read_text() if record.exists() else ""


def _not_called_withdrawn(gate: Gate) -> None:
    """``gov-cleanup`` on a branch origin no longer has, after a replace that did not
    finish: not a change given up. The gate file and what was put on GitHub stay."""
    on_github = gate.on_github()
    done = gate.run("gov-cleanup", BRANCH, worker=False)
    out = done.stdout + done.stderr
    assert done.returncode == 1 and gate.state() == "failed_not_merged", out
    assert "a replace by this checkout was not finished" in out
    assert gate.pending() == f"gate-held:{BRANCH}" and gate.on_github() == on_github


class TestANewCommitThatCannotBePushedIsFoundOutAfterTheOldOneIsGone:
    """The earlier commit is put back: origin holds what it held, and what waited for
    the owner still waits."""

    def test_a_hook_of_this_checkout_stops_it(self, gate: Gate) -> None:
        """The repository's own pre-push hook lets a removal through and stops a commit
        with no sign-off. That is not origin refusing, and not origin out of reach."""
        old = _held_signed(gate)
        hooks = gate.tmp / "hooks"
        hooks.mkdir()
        (hooks / "pre-push").write_text(PRE_PUSH.read_text())
        (hooks / "pre-push").chmod(0o755)
        gate.agent.git("config", "core.hooksPath", str(hooks))
        gate.agent.git("commit", "--quiet", "--amend", "-m", "reworded, the sign-off forgotten")
        done = gate.run("--gov", timeout=UNTIL_HELD)
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "gate_push_refused", out
        assert "a hook of this checkout refused the push" in out
        assert "could not be reached" not in out
        assert f"origin's {BRANCH} is back at {old[:8]}, as it was" in out
        assert gate.at_origin() == old and _replacing(gate) == ""
        assert gate.pending() == f"gate-held:{BRANCH}"
        still = gate.run("gov-cleanup", BRANCH, worker=False)
        assert gate.state() == "failed_not_merged", still.stdout
        assert gate.pending() == f"gate-held:{BRANCH}" and f"refs/heads/{BRANCH}" in gate.on_github()
        # The sign-off added, the run made again replaces the commit that was put back:
        # it is this checkout's, though the last push this checkout tried was another.
        gate.agent.git("commit", "--quiet", "--amend", "-s", "--no-edit")
        again = gate.run("--gov", timeout=UNTIL_HELD)
        assert gate.state() == "governance_pending", again.stdout + again.stderr
        assert gate.at_origin() == gate.agent.sha() != old

    def test_origin_refuses_it(self, gate: Gate) -> None:
        """origin checks the objects it is sent, and this commit's author line is malformed."""
        old = _held_signed(gate)
        raw = gate.agent.git("cat-file", "commit", "HEAD").stdout.replace(" <tester@", "<tester@")
        bad = subprocess.run(
            [REAL_GIT, "-C", str(gate.agent.path), "hash-object", "-t", "commit", "-w", "--stdin",
             "--literally"], input=raw, capture_output=True, text=True, check=True).stdout.strip()
        gate.agent.git("reset", "--quiet", "--hard", bad)
        done = gate.run("--gov", timeout=UNTIL_HELD)
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "gate_push_refused", out
        assert "origin refused the push" in out and "is back at" in out
        assert gate.at_origin() == old and _replacing(gate) == ""


class TestAReplaceThatWasNotFinishedIsNotAChangeWithdrawn:
    def test_neither_commit_could_be_put_there(self, gate: Gate) -> None:
        _held_signed(gate)
        new = _reworded(gate)
        shim = _shim(gate, f"if [[ {PLAIN_PUSH} ]]; then {NO_ANSWER}; fi")
        done = gate.run("--gov", timeout=UNTIL_HELD)
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "failed_gate_unreachable", out
        assert f"origin now has NO branch {BRANCH}" in out, "the report says what origin was left with"
        assert gate.at_origin() == "" and _replacing(gate).startswith(f"{BRANCH} ")
        _not_called_withdrawn(gate)
        shim.unlink()
        again = gate.run("--gov", during=_approve_what_is_held)
        assert again.returncode == 0 and gate.state() == "merged", again.stdout + again.stderr
        assert gate.lab.dev() == new and gate.pending() is None

    def test_the_run_was_killed_between_the_two(self, gate: Gate) -> None:
        _held_signed(gate)
        new = _reworded(gate)
        shim = _shim(gate, f"if [[ {PLAIN_PUSH} ]]; then kill -9 $PPID; exit 1; fi")
        gate.run("--gov", timeout=UNTIL_HELD)
        assert gate.at_origin() == "" and gate.pending() == f"gate-held:{BRANCH}"
        shim.unlink()
        _not_called_withdrawn(gate)
        again = gate.run("--gov", during=_approve_what_is_held)
        assert again.returncode == 0 and gate.state() == "merged", again.stdout + again.stderr
        assert gate.lab.dev() == new and _replacing(gate) == ""

    def test_the_removal_landed_and_its_answer_was_lost(self, gate: Gate) -> None:
        """Nothing says whether the branch is gone, so the gap stays recorded, and no
        push follows a removal that did not report."""
        _held_signed(gate)
        _reworded(gate)
        pushes = gate.tmp / "plain-pushes"
        shim = _shim(gate, (
            f'if [[ {PLAIN_PUSH} ]]; then echo "$*" >> "{pushes}"; fi\n'
            f'if [[ {REMOVAL} ]]; then {REAL_GIT} "$@"; '
            'echo "fatal: the remote end hung up unexpectedly" >&2; exit 128; fi'))
        done = gate.run("--gov", timeout=UNTIL_HELD)
        assert done.returncode == 1 and gate.state() == "failed_gate_unreachable", done.stdout
        assert gate.at_origin() == "" and not pushes.exists()
        shim.unlink()
        _not_called_withdrawn(gate)
        again = gate.run("--gov", during=_approve_what_is_held)
        assert again.returncode == 0 and gate.state() == "merged", again.stdout + again.stderr

    def test_a_removal_origin_refuses_leaves_no_record_of_a_gap(self, gate: Gate) -> None:
        """An origin that lets no branch be deleted: the earlier commit stays, the run
        is refused, and the branch being there is not recorded as a replace under way."""
        old = _held_signed(gate)
        gitio.git(gate.lab.bare, "config", "receive.denyDeletes", "true")
        _reworded(gate)
        done = gate.run("--gov", timeout=UNTIL_HELD)
        assert done.returncode == 1 and gate.state() == "gate_push_refused", done.stdout + done.stderr
        assert gate.at_origin() == old and _replacing(gate) == ""


class TestAPushThatLandedAndWasNotRecorded:
    """The record of a push is written before the push, and a branch at origin that is
    the very commit this checkout has under that name is this checkout's."""

    @pytest.mark.parametrize("how", ["the run was killed", "the answer was lost"])
    def test_the_branch_is_still_this_checkout_s_when_the_trunk_moves(self, gate: Gate, how: str) -> None:
        _held_signed(gate)
        mine = _reworded(gate)
        end = "kill -9 $PPID; exit 1" if how == "the run was killed" else (
            'echo "fatal: the remote end hung up unexpectedly" >&2; exit 128')
        shim = _shim(gate, f'if [[ {PLAIN_PUSH} ]]; then {REAL_GIT} "$@"; {end}; fi')
        gate.run("--gov", timeout="3", worker=False)
        assert gate.at_origin() == mine, "the push did land"
        shim.unlink()
        gate.lab.drain()
        gate.move_dev({"docs/other.md": "theirs\n"})
        done = gate.run("--gov", timeout="5")
        out = done.stdout + done.stderr
        assert gate.state() == "governance_pending", out
        assert "this checkout did not push" not in out and "it is replaced" in out
        assert gate.at_origin() == gate.agent.sha() != mine
        assert _replacing(gate) == "", "the branch is back: no replace is under way"

    def test_and_when_the_commit_is_changed_again_before_the_next_run(self, gate: Gate) -> None:
        """origin's branch is then a commit this checkout no longer has under that name,
        and only the record written before the push says whose it is."""
        _held_signed(gate)
        landed = _reworded(gate)
        shim = _shim(gate, f'if [[ {PLAIN_PUSH} ]]; then {REAL_GIT} "$@"; kill -9 $PPID; exit 1; fi')
        gate.run("--gov", timeout="3", worker=False)
        assert gate.at_origin() == landed
        shim.unlink()
        gate.agent.git("commit", "--quiet", "--amend", "-s", "-m", "reworded once more")
        done = gate.run("--gov", timeout="5")
        out = done.stdout + done.stderr
        assert gate.state() == "governance_pending", out
        assert "it is replaced" in out and gate.at_origin() == gate.agent.sha() != landed

    def test_a_checkout_that_lost_its_record_still_knows_its_own_commit_at_origin(
            self, gate: Gate) -> None:
        mine = _held_signed(gate)
        (gate.agent.path / ".git" / "AUTOPR_GATE_PUSHED").unlink()
        gate.move_dev({"docs/other.md": "theirs\n"})
        done = gate.run("--gov", timeout="5")
        out = done.stdout + done.stderr
        assert gate.state() == "governance_pending", out
        assert "it is replaced" in out and gate.at_origin() == gate.agent.sha() != mine

    def test_a_commit_at_origin_that_is_not_this_checkout_s_is_still_not_replaced(
            self, gate: Gate) -> None:
        """The other side of the same rule: lost record, and origin's branch is a
        commit this checkout does not have under that name."""
        _held_signed(gate)
        (gate.agent.path / ".git" / "AUTOPR_GATE_PUSHED").unlink()
        theirs = gate.at_origin()
        _reworded(gate)
        done = gate.run("--gov", timeout=UNTIL_HELD)
        assert done.returncode == 1 and gate.state() == "push_rejected_diverged", done.stdout
        assert gate.at_origin() == theirs


class TestAskingAgainRemovesTheBranchOrSaysItCouldNot:
    def _red(self, gate: Gate) -> str:
        tip = gate.change(CODE)
        gate.lab.plan(steps={"lint": 0, "pytest": 1})
        assert gate.run().returncode == 1
        gate.lab.plan()
        return tip

    def test_a_removal_that_did_not_reach_origin_ends_the_run_at_once(self, gate: Gate) -> None:
        """With the branch still there, pushing the same commit is no push to git:
        nothing is queued, and the run used to wait its whole time and then say the
        branch was queued."""
        self._red(gate)
        _shim(gate, f"if [[ {REMOVAL} ]]; then {NO_ANSWER}; fi")
        started = time.monotonic()
        done = gate.run(timeout="60")
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "failed_gate_unreachable", out
        assert time.monotonic() - started < 30 and "still queued" not in out
        assert "could not be reached to ask again" in out and gate.lab.queue() == []

    def test_a_commit_somebody_pushed_onto_it_meanwhile_is_not_removed(self, gate: Gate) -> None:
        self._red(gate)
        other = gate.lab.clone("agent-b")
        other.git("checkout", "--quiet", "-B", BRANCH, f"origin/{BRANCH}")
        theirs = other.commit({"theirs.txt": "theirs\n"}, "another clone's commit")
        _shim(gate, (f"if [[ {REMOVAL} ]]; then "
                     f'{REAL_GIT} -C "{other.path}" push --quiet origin HEAD:refs/heads/{BRANCH}; fi'))
        done = gate.run(timeout="3", worker=False)
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "gate_push_refused", out
        assert gate.at_origin() == theirs and "could not be removed to be pushed again" in out


class TestTheTwoPushesOfAReplace:
    @pytest.mark.parametrize("refuses_forced_pushes", ["true", "false"])
    def test_a_branch_somebody_creates_between_them_is_not_overwritten(
            self, gate: Gate, refuses_forced_pushes: str) -> None:
        """Whatever origin's own setting: the second push is a plain one."""
        gitio.git(gate.lab.bare, "config", "receive.denyNonFastForwards", refuses_forced_pushes)
        _held_signed(gate)
        _reworded(gate)
        other = gate.lab.clone("agent-b")
        other.git("checkout", "--quiet", "-B", BRANCH, "origin/dev")
        theirs = other.commit({"theirs.txt": "theirs\n"}, "another clone's commit")
        created = gate.tmp / "created-once"
        _shim(gate, (f'if [[ {PLAIN_PUSH} && ! -e "{created}" ]]; then : > "{created}"; '
                     f'{REAL_GIT} -C "{other.path}" push --quiet origin HEAD:refs/heads/{BRANCH}; fi'))
        done = gate.run("--gov", timeout="3", worker=False)
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "gate_push_refused", out
        assert gate.at_origin() == theirs

    def test_a_commit_added_on_top_goes_up_with_no_removal(self, gate: Gate) -> None:
        """origin's branch is an ancestor of the new tip: one plain push, and the branch
        is at no moment absent."""
        gate.change(CODE)
        gate.lab.plan(steps={"lint": 0, "pytest": 1})
        assert gate.run().returncode == 1
        gate.lab.plan()
        tip = gate.agent.commit({"src/fix.py": "z = 3\n"}, "the fix, on top")
        pushes = gate.tmp / "pushes-to-origin"
        _shim(gate, f'if [[ "$*" == "push --quiet "*" origin "* || "$*" == "push --quiet origin "* ]]; then echo "$*" >> "{pushes}"; fi')
        done = gate.run()
        assert done.returncode == 0 and gate.lab.dev() == tip, done.stdout + done.stderr
        first = pushes.read_text().splitlines()[0]
        assert first == f"push --quiet origin {tip}:refs/heads/{BRANCH}", first

    def test_a_first_push_that_does_not_reach_origin_is_said_as_that(self, gate: Gate) -> None:
        gate.change(CODE)
        _shim(gate, f"if [[ {PLAIN_PUSH} ]]; then {NO_ANSWER}; fi")
        done = gate.run()
        out = done.stdout + done.stderr
        assert done.returncode == 1 and gate.state() == "failed_gate_unreachable", out
        assert "origin could not be reached for the push" in out and "NO branch" not in out


def test_the_lab_s_repository_refuses_a_forced_push_to_a_branch_as_a_shared_one_does(
        gate: Gate) -> None:
    """Every test of a replace here rests on this: with a repository that takes forced
    pushes, a return to the forced push would pass them all."""
    gate.change(CODE)
    assert gate.agent.push(f"HEAD:refs/heads/{BRANCH}").returncode == 0
    old = gate.agent.sha()
    gate.agent.git("commit", "--quiet", "--amend", "-m", "reworded")
    for how in ("--force", f"--force-with-lease=refs/heads/{BRANCH}:{old}"):
        refused = gate.agent.git("push", "--quiet", how, "origin", f"HEAD:refs/heads/{BRANCH}", check=False)
        assert refused.returncode != 0 and "non-fast-forward" in refused.stderr, refused.stderr
    assert gate.at_origin() == old
