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
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from _forge_github_harness import bindir_with_fakes, calls, fake_repo, run_script
from _homelab_harness import Clone, Lab, gitio, lab_config, make_lab, worker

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


class Gate:
    """A lab, an agent's clone of it with GitHub as a second remote, and a way to
    run ``auto-pr`` there while the lab's worker works."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
            env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        """``auto-pr`` in the agent's clone. While it runs, a thread drains the lab's
        queue as the worker does, calling ``during`` before each look at it."""
        stop = threading.Event()

        def work() -> None:
            try:
                while not stop.is_set():
                    if during is not None:
                        during(self)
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
        full_env.update(env or {})
        args = argv if argv and argv[0] in ("gov-cleanup", "wait") else (
            mode, "--timeout", timeout, *argv)
        try:
            done, logs = run_script("auto-pr", self.agent.path, tuple(args),
                                    fixtures=GITHUB_ANSWERS, bindir=self.bindir, env=full_env)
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
        assert "Pushing" not in done.stdout and "origin has" in done.stdout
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

    def test_a_queue_of_vprs_is_not_added_to_and_the_run_says_how_to_deliver_it(
            self, gate: Gate) -> None:
        tip = gate.change(CODE)
        queue = gate.agent.path / ".git" / "PR_QUEUE"
        entry = ('{"vpr":1,"branch":"someone/feat/earlier","base":"dev","title":"earlier",'
                 '"desc":"","sha":"0","ts":"2026-01-01T00:00:00Z"}\n')
        queue.write_text(entry)
        done = gate.run()
        assert done.returncode == 1 and gate.state() == "failed_gate_queue_not_empty"
        assert "someone/feat/earlier" in done.stdout and queue.read_text() == entry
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
        done = gate.run("--gov", timeout="3")
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "governance_pending", out
        assert gate.pending() == f"gate:{BRANCH}"
        assert gate.lab.dev() == before and gate.agent.sha() == tip
        assert "hg-approve" in out and "Not approved in this run's time" in out

    def test_run_again_after_the_approval_it_finishes(self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout="3").returncode == 0
        assert gate.owner.approve(tip).returncode == 0
        gate.lab.drain()
        assert gate.lab.dev() == tip
        done = gate.run("--gov")
        assert done.returncode == 0 and gate.state() == "merged", done.stdout + done.stderr
        assert gate.local_branches() == ["dev"] and gate.pending() is None
        assert len(gate.lab.runs()) == 1, "nothing was run a second time"

    def test_gov_cleanup_by_branch_name_finishes_it_too(self, gate: Gate) -> None:
        tip = gate.change(GOVERNED)
        assert gate.run("--gov", timeout="3").returncode == 0
        refused = gate.run("gov-cleanup", BRANCH)
        assert refused.returncode == 1 and gate.state() == "failed_not_merged"
        assert BRANCH in gate.local_branches() and gate.pending() == f"gate:{BRANCH}"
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
        assert gate.run("--gov", timeout="3").returncode == 0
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
        done = gate.run("--gov", timeout="3")
        out = done.stdout + done.stderr
        assert done.returncode == 0 and gate.state() == "governance_pending", out
        assert f"git fetch origin {BRANCH} && git diff origin/dev...FETCH_HEAD" in out
        assert [c for c in gate.asked_github() if c["method"] == "POST"] == []

    def test_with_no_github_credential_nothing_is_sent_there(self, gate: Gate) -> None:
        before = gate.on_github()
        gate.change(GOVERNED)
        done = gate.run("--gov", timeout="3", env={"HG_GITHUB_TOKEN": ""})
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
        assert "gov-cleanup 55" in out and gate.pending() == f"gate:{BRANCH}"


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

    def _cleanup(self, tmp_path: Path, answer: dict[str, Any]) -> tuple[int, bool]:
        repo = fake_repo(tmp_path, "https://github.com/o/r.git")
        gate_file = repo / ".git" / "PR_PENDING"
        gate_file.write_text("42\n")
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
