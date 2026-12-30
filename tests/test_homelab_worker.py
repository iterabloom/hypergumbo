# SPDX-License-Identifier: AGPL-3.0-or-later
"""The homelab worker: a pushed branch is tested, and the trunk moves only on a green.

The worker is ``scripts/homelab/worker`` (``hglab/worker.py``). Each test pushes branches
to a throwaway bare repository with the real hooks installed, then has the worker take
the queue. The command that would run ``woodpecker exec`` is a stand-in that records
what it was given and reports the step results a test chose
(``tests/_homelab_harness.py``); everything on either side of it is the real code on
real git objects.

What is pinned, by the ending each case must reach:

* **green** moves the trunk to the tested tip, by a fast-forward, and writes a note that
  records what was tested and where;
* **a stale tip** is found before any run is spent, and found again at the fast-forward
  when the trunk moved while the run was under way;
* **an empty changed-files list** is refused and never run: the pipeline tool would read
  it as one file with an empty name, leave most steps out, and exit 0;
* **a green that left out pytest** when code changed is a red;
* **red** leaves the trunk where it was, with a result the pusher reads with a fetch;
* **a change the owner approves** waits for the owner's approval of that change: the
  exact tip, or a later tip with the same patch (a clean rebase). A rebase that changed
  the content, an approval the owner is not on record as having pushed, and an approval
  whose name is not the commit it points at count for nothing;
* **the scheduled-run gate** stops a merge before a run and again before the trunk moves,
  with the trunk's own gate script as well as with a stand-in;
* **a branch that changes the pipeline** is not run here, and the pipeline that IS run is
  the trunk's;
* **a job no runner claims**, or whose runner is lost or reports its machine broken, is
  run on this machine, and none of those is a red;
* **a path-triggered workflow** the settings name is run after a green main run when the
  change touches the paths the workflow's own file names on the trunk, and the merge
  then needs every step that file names to have run and passed. With none named,
  nothing more is run.
"""
# covers: scripts/homelab/worker
# covers: scripts/homelab/run-exec
# covers: scripts/homelab/hglab/worker.py
# covers: scripts/homelab/hglab/execrun.py
# covers: scripts/homelab/hglab/pathflow.py

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from _homelab_harness import HOMELAB, REPO_ROOT, Clone, Lab, make_lab
from hglab import approvals, execrun, gitio, jobqueue, worker
from hglab import config as lab_config

CODE = {"src/app.py": "print('changed')\n"}
DOCS = {"README.md": "changed\n"}
GOVERNED = {"GOVERNED.md": "new rules\n"}


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return make_lab(tmp_path, monkeypatch)


@pytest.fixture
def agent(lab: Lab) -> Clone:
    return lab.clone("agent-a")


def _flag(run: dict[str, Any], name: str) -> list[str]:
    """Every value the stand-in was given for one flag."""
    argv = run["argv"]
    return [argv[i + 1] for i, word in enumerate(argv) if word == name]


def _envs(run: dict[str, Any]) -> list[str]:
    """The ``--env`` values of a run, its own name aside (it differs each time)."""
    return [value for value in _flag(run, "--env")
            if not value.startswith(f"{execrun.RUN_VARIABLE}=")]


# ── green ───────────────────────────────────────────────────────────────────

def test_a_green_branch_moves_the_trunk_and_leaves_a_note(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    tip = agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "merged", outcome.detail
    assert lab.dev() == tip
    assert lab.queue() == []

    note = lab.note(tip)
    assert note is not None
    assert note["verdict"] == "passed"
    assert note["tip"] == tip and note["previous"] == before
    assert note["tree"] == gitio.git(lab.bare, "rev-parse", f"{tip}^{{tree}}")
    assert note["previous_tree"] == gitio.git(lab.bare, "rev-parse", f"{before}^{{tree}}")
    assert note["steps"] == {"lint": 0, "pytest": 0}
    assert note["machine"] == "lab-machine"
    assert note["cli_version"] == "stub-cli 1" and note["image_digest"] == "sha256:stub"
    assert note["branch"] == "feat/x" and note["offline"] is False and note["skipped"] == {}

    result = lab.result("feat/x")
    assert result["state"] == "merged" and result["tip"] == tip
    assert result["steps"] == {"lint": 0, "pytest": 0}
    assert [record["state"] for record in lab.log()] == ["merged"]


def test_the_run_is_given_the_tip_in_a_clone_whose_origin_is_itself(lab: Lab,
                                                                   agent: Clone) -> None:
    """The pipeline fetches its base with ``git fetch origin dev``. In the clone the
    worker makes, origin is the clone and its dev is the trunk, so that fetch and the
    merge-base after it work with no network and no change to the pipeline."""
    before = lab.dev()
    tip = agent.work("feat/x", {**CODE, "docs/new.md": "new\n"})
    lab.drain()
    (run,) = lab.runs()
    assert run["head"] == tip and run["trunk"] == before
    assert run["origin"] == "." and run["clean"] is True
    assert run["machine"] == "lab-machine"
    argv = run["argv"]
    assert argv[:5] == ["--disable-update-check", "exec", "--local", "--backend-engine",
                        "docker"]
    assert _flag(run, "--pipeline-event") == ["pull_request"]
    assert _flag(run, "--commit-branch") == ["dev"]
    assert _flag(run, "--commit-sha") == [tip]
    assert _flag(run, "--commit-refspec") == ["feat/x:dev"]
    assert _flag(run, "--pipeline-changed-files") == ["docs/new.md,src/app.py"]
    assert _flag(run, "--repo-clone-ssh-url") == ["git@github.com:iterabloom/hypergumbo.git"]
    assert _envs(run) == ["CI_REPO=iterabloom/hypergumbo"]
    assert len(run["run_id"]) == 16
    assert f"{execrun.RUN_VARIABLE}={run['run_id']}" in _flag(run, "--env")
    assert _flag(run, "--timeout") == ["2h"]
    assert _flag(run, "--backend-docker-volumes") == []
    assert argv[-1].endswith("pipeline.yml")
    clone = Path(_flag(run, "--repo-path")[0])
    assert not clone.exists(), "the clone is removed when the run is over"
    assert (clone.parent / "log.txt").read_text() == "the run's log\n"


def test_the_trunk_only_ever_fast_forwards_through_a_chain_of_greens(lab: Lab) -> None:
    a, b = lab.clone("agent-a"), lab.clone("agent-b")
    first = a.work("feat/one", {"one.py": "1\n"})
    assert lab.states() == ["merged"]
    second = b.work("feat/two", {"two.py": "2\n"})
    assert lab.states() == ["merged"]
    assert lab.dev() == second
    assert gitio.is_ancestor(lab.bare, first, second)
    assert [run["trunk"] for run in lab.runs()][1] == first


def test_a_change_to_documents_alone_needs_no_pytest_step(lab: Lab, agent: Clone) -> None:
    lab.plan(steps={"lint": 0})
    tip = agent.work("feat/docs", DOCS)
    assert lab.states() == ["merged"]
    assert lab.dev() == tip


# ── the stale tip ───────────────────────────────────────────────────────────

def test_a_stale_tip_is_found_before_any_run(lab: Lab) -> None:
    a, b = lab.clone("agent-a"), lab.clone("agent-b")
    b.start("feat/late")
    b.commit({"late.py": "late\n"})
    merged = a.work("feat/first", {"first.py": "first\n"})
    assert lab.states() == ["merged"]
    assert b.push("HEAD:refs/heads/feat/late").returncode == 0
    (outcome,) = lab.drain()
    assert outcome.state == "stale"
    assert "rebase and push again" in outcome.detail
    assert lab.dev() == merged
    assert len(lab.runs()) == 1, "no run was spent on the stale tip"
    assert lab.note(b.sha()) is None


def test_a_trunk_that_moved_during_the_run_refuses_the_fast_forward(lab: Lab) -> None:
    a, b = lab.clone("agent-a"), lab.clone("agent-b")
    tip = a.work("feat/x", {"x.py": "x\n"})
    other = b.work("feat/other", {"other.py": "other\n"})
    lab.plan(move_trunk_to=other)
    states = lab.states()
    assert states == ["stale-after-run", "already-merged"]
    assert lab.dev() == other, "the trunk is where the other writer put it"
    assert not gitio.is_ancestor(lab.bare, tip, lab.dev())
    assert lab.note(tip) is None
    assert len(lab.runs()) == 1
    assert "moved during the run" in lab.log()[0]["detail"]


def test_a_branch_pushed_twice_is_tested_once_at_its_newer_tip(lab: Lab, agent: Clone) -> None:
    agent.work("feat/x", {"x.py": "1\n"})
    newer = agent.commit({"x.py": "2\n"})
    assert agent.push("HEAD:refs/heads/feat/x").returncode == 0
    assert lab.states() == ["superseded", "merged"]
    assert [run["head"] for run in lab.runs()] == [newer]
    assert lab.dev() == newer


def test_a_branch_deleted_before_its_turn_is_not_run(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    agent.work("feat/x", CODE)
    assert agent.push(":refs/heads/feat/x").returncode == 0
    assert lab.states() == ["superseded"]
    assert lab.runs() == [] and lab.dev() == before


# ── every ending is where the pusher can read it ────────────────────────────

def _fetched_result(clone: Clone, branch: str) -> dict[str, Any]:
    clone.git("fetch", "--quiet", "origin", f"+refs/results/heads/{branch}")
    result: dict[str, Any] = json.loads(clone.git("show", "FETCH_HEAD:result.json").stdout)
    return result


def test_an_ending_with_no_run_is_read_with_a_fetch_too(lab: Lab) -> None:
    """The pusher cannot read the worker's files. Whatever kept the trunk from moving,
    it learns by fetching its branch's result."""
    a, b = lab.clone("agent-a"), lab.clone("agent-b")
    b.start("feat/late")
    late = b.commit({"late.py": "late\n"})
    a.work("feat/first", {"first.py": "first\n"})
    assert lab.states() == ["merged"]
    assert b.push("HEAD:refs/heads/feat/late").returncode == 0
    b.work("feat/empty", {})
    b.work("feat/pipeline", {".woodpecker/woodpecker.yml": "steps: []\n"})
    assert lab.states() == ["stale", "no-changes", "fallback"]
    stale = _fetched_result(b, "feat/late")
    assert stale["state"] == "stale" and stale["tip"] == late
    assert "rebase and push again" in stale["detail"]
    assert _fetched_result(b, "feat/empty")["state"] == "no-changes"
    assert "pull request on GitHub" in _fetched_result(b, "feat/pipeline")["detail"]
    assert _fetched_result(a, "feat/first")["state"] == "merged"


def test_a_held_branchs_result_says_what_it_waits_for_and_then_that_it_merged(
        lab: Lab, agent: Clone) -> None:
    tip = agent.work("feat/gov", GOVERNED)
    assert lab.states() == ["awaiting-approval"]
    held = _fetched_result(agent, "feat/gov")
    assert held["state"] == "awaiting-approval" and held["needs"] == ["GOVERNED.md"]
    assert f"refs/approvals/{tip}" in held["detail"]
    assert held["steps"] == {"lint": 0, "pytest": 0}
    assert lab.clone("owner").approve(tip).returncode == 0
    lab.drain()
    assert _fetched_result(agent, "feat/gov")["state"] == "merged"


def test_a_blocked_merge_says_so_in_the_branchs_result(lab: Lab, agent: Clone) -> None:
    lab.gate({"exit": 3, "say": "scheduled gate: the full suite is RED at 1234"})
    agent.work("feat/x", CODE)
    lab.drain()
    result = _fetched_result(agent, "feat/x")
    assert result["state"] == "blocked-scheduled-red"
    assert "the full suite is RED" in result["detail"]
    # The same tip pushed again is no push at all, so the result says what is.
    assert agent.push("HEAD:refs/heads/feat/x").returncode == 0
    assert lab.queue() == []
    assert "delete the branch here and push it again" in result["detail"]
    assert agent.push(":refs/heads/feat/x").returncode == 0
    assert agent.push("HEAD:refs/heads/feat/x").returncode == 0
    assert [entry["branch"] for entry in lab.queue()] == ["feat/x"]


# ── the empty changed-files list ────────────────────────────────────────────

def test_a_tip_that_changes_no_file_is_refused_and_never_run(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    agent.start("feat/empty")
    agent.commit(message="a commit with no change")
    assert agent.push("HEAD:refs/heads/feat/empty").returncode == 0
    (outcome,) = lab.drain()
    assert outcome.state == "no-changes"
    assert "nothing is run" in outcome.detail
    assert lab.runs() == [] and lab.dev() == before


def test_a_change_and_its_undoing_change_no_file_either(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    agent.start("feat/undone")
    agent.commit({"src/app.py": "print('changed')\n"})
    agent.commit({"src/app.py": "print('hello')\n"})
    assert agent.push("HEAD:refs/heads/feat/undone").returncode == 0
    assert lab.states() == ["no-changes"]
    assert lab.runs() == [] and lab.dev() == before


def test_the_invocation_refuses_a_list_it_cannot_pass_faithfully(lab: Lab) -> None:
    config = lab.config()
    for changed, said in ([], "no changed files"), (["a.py", "b,c.py"], "holds a comma"):
        with pytest.raises(ValueError, match=said):
            execrun.exec_arguments(config, clone=Path("/c"), pipeline=Path("/p.yml"),
                                   tip="t", branch="b", changed=changed, offline=False)


def test_a_file_name_with_a_comma_is_refused_and_never_run(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    agent.work("feat/comma", {"a,b.py": "x\n"})
    (outcome,) = lab.drain()
    assert outcome.state == "refused"
    assert "holds a comma" in outcome.detail
    assert lab.runs() == [] and lab.dev() == before


# ── red ─────────────────────────────────────────────────────────────────────

def test_a_green_without_pytest_is_a_red_when_code_changed(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    lab.plan(steps={"lint": 0, "mypy": 0}, exit=0)
    tip = agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "red"
    assert "code changed and the pytest step did not run" in outcome.detail
    assert lab.dev() == before and lab.note(tip) is None
    assert lab.result("feat/x")["state"] == "red"


@pytest.mark.parametrize(("plan", "said"), [
    ({"steps": {"lint": 0, "pytest": 1}, "exit": 1}, "pytest: exit 1"),
    ({"steps": {"lint": 2, "pytest": 0}, "exit": 0}, "lint: exit 2"),
    ({"steps": {"lint": 0, "pytest": None}, "exit": 0},
     "pytest: started, and its end was not seen"),
    ({"steps": {"lint": 0, "pytest": 0}, "exit": 1}, "the pipeline tool exited 1"),
    ({"steps": {}, "exit": 0}, "no step ran"),
])
def test_what_makes_a_run_red(lab: Lab, agent: Clone, plan: dict[str, Any], said: str) -> None:
    before = lab.dev()
    lab.plan(**plan)
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "red"
    assert said in outcome.detail
    assert lab.dev() == before


def test_a_red_result_is_read_with_a_fetch(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    lab.plan(steps={"lint": 0, "pytest": 1}, exit=1, log="FAILED tests/test_app.py::test_it\n")
    tip = agent.work("feat/x", CODE)
    assert lab.states() == ["red"]
    agent.git("fetch", "--quiet", "origin", "refs/results/heads/feat/x")
    result = json.loads(agent.git("show", "FETCH_HEAD:result.json").stdout)
    assert result["state"] == "red" and result["tip"] == tip and result["trunk_at"] == before
    assert result["problems"] == ["the pipeline tool exited 1", "pytest: exit 1"]
    assert result["steps"] == {"lint": 0, "pytest": 1}
    assert agent.git("show", "FETCH_HEAD:log.txt").stdout == "FAILED tests/test_app.py::test_it\n"
    assert lab.dev() == before and lab.note(tip) is None


def test_a_fixed_branch_merges_after_its_red(lab: Lab, agent: Clone) -> None:
    lab.plan(steps={"lint": 0, "pytest": 1}, exit=1)
    agent.work("feat/x", CODE)
    assert lab.states() == ["red"]
    lab.plan()
    fixed = agent.commit({"src/app.py": "print('fixed')\n"})
    assert agent.push("HEAD:refs/heads/feat/x").returncode == 0
    assert lab.states() == ["merged"]
    assert lab.dev() == fixed and lab.result("feat/x")["state"] == "merged"


# ── told there is no network ────────────────────────────────────────────────

DOWN = [sys.executable, "-c", "raise SystemExit(1)"]
UP = [sys.executable, "-c", "raise SystemExit(0)"]


def test_a_run_is_told_there_is_no_network_only_when_the_check_says_so(lab: Lab,
                                                                      agent: Clone) -> None:
    lab.set(network_check=UP)
    agent.work("feat/up", {"up.py": "1\n"})
    assert lab.states() == ["merged"]
    lab.set(network_check=DOWN, cache_dir="/srv/cache")
    lab.plan(outcomes={"audit": "skipped: pip-audit looks up advisories online"})
    lab.clone("agent-b").work("feat/down", {"down.py": "1\n"})
    assert lab.states() == ["merged"]
    up, down = lab.runs()
    assert _envs(up) == ["CI_REPO=iterabloom/hypergumbo"]
    assert _envs(down) == ["CI_REPO=iterabloom/hypergumbo", "HG_CI_NETWORK=none"]
    assert up["run_id"] != down["run_id"]
    assert _flag(down, "--backend-docker-volumes") == ["/srv/cache:/ci-cache:ro"]
    note = lab.note(lab.dev())
    assert note is not None and note["offline"] is True
    assert note["skipped"] == {"audit": "skipped: pip-audit looks up advisories online"}


def test_only_the_audit_and_the_probe_may_end_early_for_want_of_a_network(
        lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    lab.set(network_check=DOWN)
    lab.plan(outcomes={"audit": "skipped: x", "pytest": "skipped: no network"})
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "red"
    assert "pytest: ended early for want of a network" in outcome.detail
    assert lab.dev() == before


def test_a_step_that_ended_early_in_a_run_not_told_so_is_a_red(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    lab.plan(outcomes={"audit": "skipped: x"})
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "red"
    assert "in a run that was not told it had none" in outcome.detail
    assert lab.dev() == before


# ── the pipeline is the trunk's ─────────────────────────────────────────────

def test_a_branch_that_changes_the_pipeline_is_not_run_here(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    agent.work("feat/pipeline", {".woodpecker/woodpecker.yml":
                                 "steps:\n  - name: pytest\n    privileged: true\n"})
    (outcome,) = lab.drain()
    assert outcome.state == "fallback"
    assert "Open a pull request on GitHub" in outcome.detail
    assert lab.runs() == [] and lab.dev() == before


def test_the_pipeline_that_is_run_is_the_trunks(lab: Lab, agent: Clone) -> None:
    agent.work("feat/x", CODE)
    lab.drain()
    (run,) = lab.runs()
    assert run["pipeline"].strip() == lab.show("refs/heads/dev~1:.woodpecker/woodpecker.yml")
    assert "the trunk's pipeline" in run["pipeline"]


# ── the owner's approval ────────────────────────────────────────────────────

def test_a_governed_change_waits_for_the_owner_and_merges_on_the_run_it_had(
        lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    tip = agent.work("feat/gov", GOVERNED)
    (outcome,) = lab.drain()
    assert outcome.state == "awaiting-approval"
    assert outcome.data["needs"] == ["GOVERNED.md"]
    assert f"refs/approvals/{tip}" in outcome.detail
    assert lab.dev() == before and lab.note(tip) is None

    assert lab.clone("owner").approve(tip).returncode == 0
    (seen,) = lab.drain()
    assert seen.state == "approval-seen" and seen.data["merged"] == ["feat/gov"]
    assert lab.dev() == tip
    assert len(lab.runs()) == 1, "the green it already had is the green it merges on"
    note = lab.note(tip)
    assert note is not None and note["steps"] == {"lint": 0, "pytest": 0}
    assert worker.read_awaiting(lab.config()) == []


def test_an_approval_given_before_the_run_merges_straight_away(lab: Lab, agent: Clone) -> None:
    tip = agent.work("feat/gov", GOVERNED)
    assert lab.clone("owner").approve(tip).returncode == 0
    assert lab.states() == ["merged", "approval-seen"]
    assert lab.dev() == tip


def test_the_last_matching_codeowners_line_decides(lab: Lab) -> None:
    a, b = lab.clone("agent-a"), lab.clone("agent-b")
    free = a.work("feat/free", {"gov/free/notes.md": "free\n"})
    assert lab.states() == ["merged"]
    assert lab.dev() == free
    b.work("feat/held", {"gov/rules.md": "held\n", "src/app.py": "print(1)\n"})
    (outcome,) = lab.drain()
    assert outcome.state == "awaiting-approval" and outcome.data["needs"] == ["gov/rules.md"]
    assert lab.dev() == free


def _awaiting_then_trunk_moves(lab: Lab, agent: Clone) -> str:
    """A governed branch is green and waiting; then another branch merges."""
    tip = agent.work("feat/gov", GOVERNED)
    assert lab.states() == ["awaiting-approval"]
    lab.clone("agent-b").work("feat/other", {"other.py": "other\n"})
    assert lab.states() == ["merged"]
    return tip


def test_an_approval_covers_the_same_change_after_a_clean_rebase(lab: Lab,
                                                                agent: Clone) -> None:
    """The trunk moves many times a day. Without this the owner would approve the same
    change again after each move."""
    approved = _awaiting_then_trunk_moves(lab, agent)
    moved = lab.dev()
    assert lab.clone("owner").approve(approved).returncode == 0
    assert lab.states() == ["approval-seen"]
    assert lab.dev() == moved, "approved, but tested on a trunk that has since moved"
    assert "rebase and push again" in lab.log()[-2]["detail"]

    agent.git("fetch", "--quiet", "origin")
    agent.git("rebase", "--quiet", "origin/dev")
    rebased = agent.sha()
    assert rebased != approved
    assert agent.push("HEAD:refs/heads/feat/gov", force=True).returncode == 0
    assert lab.states() == ["merged"]
    assert lab.dev() == rebased
    assert len(lab.approvals()) == 1, "the owner was asked once"
    assert [run["head"] for run in lab.runs()][-1] == rebased, "and it was tested where it lands"


def test_an_approval_does_not_cover_a_rebase_that_changed_the_content(lab: Lab,
                                                                     agent: Clone) -> None:
    approved = _awaiting_then_trunk_moves(lab, agent)
    moved = lab.dev()
    assert lab.clone("owner").approve(approved).returncode == 0
    lab.drain()
    agent.git("fetch", "--quiet", "origin")
    agent.git("rebase", "--quiet", "origin/dev")
    (agent.path / "GOVERNED.md").write_text("new rules, and one more\n")
    agent.git("commit", "--quiet", "--all", "--amend", "--no-edit")
    assert agent.push("HEAD:refs/heads/feat/gov", force=True).returncode == 0
    (outcome,) = lab.drain()
    assert outcome.state == "awaiting-approval"
    assert lab.dev() == moved


def test_a_later_commit_on_an_approved_branch_is_not_covered(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    tip = agent.work("feat/gov", GOVERNED)
    assert lab.clone("owner").approve(tip).returncode == 0
    agent.commit({"GOVERNED.md": "new rules\nand a line the owner did not see\n"})
    assert agent.push("HEAD:refs/heads/feat/gov").returncode == 0
    states = lab.states()
    assert states == ["superseded", "approval-seen", "awaiting-approval"]
    assert lab.dev() == before


def test_an_approval_ref_the_owner_did_not_push_counts_for_nothing(lab: Lab,
                                                                  agent: Clone) -> None:
    before = lab.dev()
    tip = agent.work("feat/gov", GOVERNED)
    assert lab.states() == ["awaiting-approval"]
    # The guard refuses the push...
    assert agent.approve(tip).returncode != 0
    # ...and a ref that reached the repository some other way has no record of a pusher.
    gitio.git(lab.bare, "update-ref", f"refs/approvals/{tip}", tip)
    jobqueue.enqueue(lab.state, {"kind": "approval", "ref": f"refs/approvals/{tip}",
                                 "commit": tip, "pusher": "owner"})
    assert lab.states() == ["approval-seen"]
    assert lab.dev() == before
    # A record that is right in every other way, and names someone who is not an owner,
    # does not count either.
    jobqueue.append_record(lab.state / "approvals.jsonl", {
        "ref": f"refs/approvals/{tip}", "commit": tip, "pusher": "agent-a", "at": time.time(),
        "identity": gitio.change_identity(lab.bare, "refs/heads/dev", tip), "trunk_at": before})
    jobqueue.enqueue(lab.state, {"kind": "approval", "ref": f"refs/approvals/{tip}",
                                 "commit": tip, "pusher": "agent-a"})
    assert lab.states() == ["approval-seen"]
    assert lab.dev() == before
    assert approvals.covering(lab.config(), tip) == ("", {})


def test_an_approval_named_for_one_commit_and_pointing_at_another_counts_for_nothing(
        lab: Lab, agent: Clone) -> None:
    """Named for the waiting tip, pointing at another commit that makes the very same
    change: the record's identity matches, and it still does not count. An approval's
    name is the commit it is of."""
    before = lab.dev()
    tip = agent.work("feat/gov", GOVERNED)
    twin = lab.clone("agent-b").work("feat/twin", GOVERNED, message="the same change, said again")
    assert twin != tip
    assert lab.states() == ["awaiting-approval", "awaiting-approval"]
    owner = lab.clone("owner")
    owner.git("fetch", "--quiet", "origin")
    done = owner.push(f"{twin}:refs/approvals/{tip}")
    assert done.returncode == 0
    assert "APPROVAL NOT COUNTED" in done.stderr
    (record,) = lab.approvals()
    assert record["identity"] == "" and "named for one commit" in record["why_not"]
    assert lab.states() == ["approval-seen"]
    assert lab.dev() == before
    assert approvals.counted(lab.config()) == {}


def test_an_approval_of_another_change_does_not_cover_this_one(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    tip = agent.work("feat/gov", GOVERNED)
    other = lab.clone("agent-b").work("feat/gov2", {"GOVERNED.md": "other rules\n"})
    assert lab.clone("owner").approve(other).returncode == 0
    states = lab.states()
    assert states == ["awaiting-approval", "merged", "approval-seen"]
    assert lab.dev() == other
    assert not gitio.is_ancestor(lab.bare, tip, lab.dev())
    assert before != other


def test_a_different_change_is_not_covered_though_a_patch_id_would_say_it_is(
        lab: Lab, agent: Clone) -> None:
    """The owner approved a line INSIDE a block. The same text with that line moved out
    of the block is another program, and ``git patch-id`` gives the two one name."""
    before = lab.dev()
    approved = agent.work("feat/gov", {"GOVERNED.md": "if a:\n    b()\n    c()\n"})
    assert lab.clone("owner").approve(approved).returncode == 0
    other = lab.clone("agent-b").work("feat/gov2", {"GOVERNED.md": "if a:\n    b()\nc()\n"})
    # The first branch is withdrawn, so only the approval of it is left to lean on.
    assert agent.push(":refs/heads/feat/gov").returncode == 0
    assert lab.states() == ["superseded", "approval-seen", "awaiting-approval"]
    assert lab.dev() == before and approvals.covering(lab.config(), other) == ("", {})


def test_an_approval_is_used_once(lab: Lab, agent: Clone) -> None:
    """The owner approves a change; a rebased copy of it merges; the owner reverts it.
    The approved commit itself never merged, so it still names the same change from the
    same content to the same content, and the same change pushed again would merge on
    the old approval if a merge did not use it up."""
    owner = lab.clone("owner")
    approved = _awaiting_then_trunk_moves(lab, agent)
    assert owner.approve(approved).returncode == 0
    lab.drain()
    agent.git("fetch", "--quiet", "origin")
    agent.git("rebase", "--quiet", "origin/dev")
    assert agent.push("HEAD:refs/heads/feat/gov", force=True).returncode == 0
    assert lab.states() == ["merged"]
    merged = agent.sha()
    note = lab.note(merged)
    assert note is not None
    assert note["approval"]["ref"] == f"refs/approvals/{approved}"
    assert note["approval"]["approved_by"] == "owner" and note["approval"]["tip"] == merged

    reverted = owner.work("feat/revert", {"GOVERNED.md": "the rules\n"})
    assert owner.approve(reverted).returncode == 0
    assert lab.states() == ["merged", "approval-seen"]
    assert lab.show("refs/heads/dev:GOVERNED.md") == "the rules"

    again = lab.clone("agent-b").work("feat/gov-again", GOVERNED)
    assert gitio.change_identity(lab.bare, "refs/heads/dev", again) == gitio.change_identity(
        lab.bare, "refs/heads/dev", approved), "the same change as the one approved"
    (outcome,) = lab.drain()
    assert outcome.state == "awaiting-approval", "and the approval is spent"
    assert lab.dev() == reverted
    assert approvals.covering(lab.config(), again) == ("", {})
    assert lab.ref(f"refs/approvals/{approved}") == "", "the merge removed what it spent"
    # Put back by some other means, the ref has only the record of the push that was
    # spent, and that one is older than the spending.
    gitio.git(lab.bare, "update-ref", f"refs/approvals/{approved}", approved)
    assert approvals.counted(lab.config()) == {}
    gitio.git(lab.bare, "update-ref", "-d", f"refs/approvals/{approved}")

    # The owner can approve the same change again, and that one counts.
    assert owner.approve(again).returncode == 0
    assert lab.states() == ["approval-seen"]
    assert lab.dev() == again


def test_a_second_approval_of_the_same_change_is_spent_with_the_first(lab: Lab,
                                                                     agent: Clone) -> None:
    """The owner approves a tip, and its rebase too. One merge spends both: a spare left
    behind would let the change merge again after the owner had reverted it."""
    owner = lab.clone("owner")
    first = _awaiting_then_trunk_moves(lab, agent)
    assert owner.approve(first).returncode == 0
    agent.git("fetch", "--quiet", "origin")
    agent.git("rebase", "--quiet", "origin/dev")
    rebased = agent.sha()
    assert agent.push("HEAD:refs/heads/feat/gov", force=True).returncode == 0
    assert owner.approve(rebased).returncode == 0
    assert "merged" in lab.states()
    assert lab.dev() == rebased
    assert lab.ref(f"refs/approvals/{first}") == "" and lab.ref(f"refs/approvals/{rebased}") == ""
    assert approvals.counted(lab.config()) == {}

    reverted = owner.work("feat/revert", {"GOVERNED.md": "the rules\n"})
    assert owner.approve(reverted).returncode == 0
    lab.drain()
    lab.clone("agent-b").work("feat/gov-again", GOVERNED)
    assert lab.states() == ["awaiting-approval"]
    assert lab.dev() == reverted


def test_an_approval_is_of_the_change_as_it_stood_not_of_whatever_the_commit_now_does(
        lab: Lab) -> None:
    """A fix to a governed file waits for approval. A second commit stacked on it undoes
    the fix and adds a file; against the trunk it changes only that file, and that is
    all the owner is shown and approves. Once the fix has merged, the same commit would
    revert it. The approval was not of that."""
    owner, a = lab.clone("owner"), lab.clone("agent-a")
    fix = a.work("feat/fix", {"GOVERNED.md": "the rules, fixed\n"})
    a.git("checkout", "--quiet", "-B", "feat/stacked")
    stacked = a.commit({"GOVERNED.md": "the rules\n", "gov/g.md": "g\n"})
    assert a.push("HEAD:refs/heads/feat/stacked").returncode == 0
    states = lab.states()
    assert states == ["awaiting-approval", "awaiting-approval"]
    assert lab.result("feat/stacked")["needs"] == ["gov/g.md"], "all the owner is shown"
    assert owner.approve(stacked).returncode == 0
    assert owner.approve(fix).returncode == 0
    lab.drain()
    assert lab.dev() == fix, "the fix merged; the stacked tip no longer changes only its file"
    assert lab.show("refs/heads/dev:GOVERNED.md") == "the rules, fixed"
    assert lab.ref(f"refs/approvals/{stacked}") == stacked, "its approval is still there"
    again = lab.clone("agent-b")
    again.git("fetch", "--quiet", "origin", "refs/heads/feat/stacked")
    assert again.push(f"{stacked}:refs/heads/feat/stacked-again").returncode == 0
    (outcome,) = lab.drain()
    assert outcome.state == "awaiting-approval"
    assert outcome.data["needs"] == ["GOVERNED.md", "gov/g.md"]
    assert lab.show("refs/heads/dev:GOVERNED.md") == "the rules, fixed"


def _fix_and_a_commit_stacked_on_it(lab: Lab) -> tuple[str, str]:
    """A fix to a governed file, and on top of it a commit that undoes the fix and adds
    a file; both pushed, both held, the stacked one reported as needing ``gov/g.md``."""
    a = lab.clone("agent-a")
    fix = a.work("feat/fix", {"GOVERNED.md": "the rules, fixed\n"})
    a.git("checkout", "--quiet", "-B", "feat/stacked")
    stacked = a.commit({"GOVERNED.md": "the rules\n", "gov/g.md": "g\n"})
    assert a.push("HEAD:refs/heads/feat/stacked").returncode == 0
    assert lab.states() == ["awaiting-approval", "awaiting-approval"]
    assert lab.result("feat/stacked")["needs"] == ["gov/g.md"], "all the owner is shown"
    return fix, stacked


def _pushed_again(lab: Lab, commit: str, branch: str) -> None:
    again = lab.clone("agent-b")
    again.git("fetch", "--quiet", "origin", commit)
    assert again.push(f"{commit}:refs/heads/{branch}").returncode == 0


def test_an_approval_given_from_a_report_the_trunk_has_since_moved_under_counts_for_nothing(
        lab: Lab) -> None:
    """The fix is approved and merges FIRST. The owner then approves the stacked commit
    from the report it already had, which lists one file. Against the trunk as it now
    is, that commit also reverts the fix: the approval is not of the change reported."""
    owner = lab.clone("owner")
    fix, stacked = _fix_and_a_commit_stacked_on_it(lab)
    assert owner.approve(fix).returncode == 0
    lab.drain()
    assert lab.dev() == fix
    done = owner.approve(stacked)
    assert done.returncode == 0
    assert "APPROVAL NOT COUNTED" in done.stderr
    assert "is not the change that was reported for it" in done.stderr
    assert "GOVERNED.md, gov/g.md" in done.stderr, "and the push says what it would cover now"
    assert approvals.counted(lab.config()) == {}
    lab.drain()
    _pushed_again(lab, stacked, "feat/stacked-again")
    (outcome,) = lab.drain()
    assert outcome.state == "awaiting-approval"
    assert outcome.data["needs"] == ["GOVERNED.md", "gov/g.md"]
    assert lab.dev() == fix and lab.show("refs/heads/dev:GOVERNED.md") == "the rules, fixed"


def test_a_commit_reported_as_two_different_changes_cannot_be_approved(lab: Lab) -> None:
    """The same, with the commit pushed again and reported again BEFORE the owner
    approves. Which report the owner read cannot be known, so neither is taken: a new
    commit is reported afresh."""
    owner = lab.clone("owner")
    fix, stacked = _fix_and_a_commit_stacked_on_it(lab)
    assert owner.approve(fix).returncode == 0
    lab.drain()
    _pushed_again(lab, stacked, "feat/stacked-again")
    assert lab.states() == ["awaiting-approval"]
    done = owner.approve(stacked)
    assert "APPROVAL NOT COUNTED" in done.stderr and "It needs a new commit" in done.stderr
    assert lab.states() == ["approval-seen"]
    assert lab.dev() == fix and lab.show("refs/heads/dev:GOVERNED.md") == "the rules, fixed"

    fresh = lab.clone("agent-b")
    fresh.git("fetch", "--quiet", "origin")
    fresh.git("checkout", "--quiet", "-B", "feat/fresh", stacked)
    fresh.git("commit", "--quiet", "--amend", "-m", "the same content, a new commit")
    assert fresh.push("HEAD:refs/heads/feat/fresh").returncode == 0
    assert lab.states() == ["awaiting-approval"]
    done = owner.approve(fresh.sha())
    assert "approval recorded" in done.stderr and "GOVERNED.md, gov/g.md" in done.stderr
    assert lab.states() == ["approval-seen"]
    # Shown both files, the owner may approve that change; whichever waiting commit
    # makes exactly it is what merges.
    assert lab.dev() in (fresh.sha(), stacked)
    assert lab.show("refs/heads/dev:GOVERNED.md") == "the rules"
    assert lab.show("refs/heads/dev:gov/g.md") == "g"


def test_a_spending_keeps_the_record_its_approval_was_counted_by(
        lab: Lab, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    """The cleanup runs beside the worker and may remove the covering ref between the
    check and the merge. The spending must still name the change, or a second approval
    of the same change is left unspent."""
    owner = lab.clone("owner")
    first = _awaiting_then_trunk_moves(lab, agent)
    assert owner.approve(first).returncode == 0
    lab.drain()
    agent.git("fetch", "--quiet", "origin")
    agent.git("rebase", "--quiet", "origin/dev")
    rebased = agent.sha()
    assert agent.push("HEAD:refs/heads/feat/gov", force=True).returncode == 0
    assert owner.approve(rebased).returncode == 0
    real_gate, calls = worker.gate_blocks, []

    def gate(config: Any, tip: str) -> str:
        calls.append(tip)
        if len(calls) == 2:      # the question asked just before the trunk moves
            removed.append(approvals.covering(config, tip)[0])
            gitio.git(lab.bare, "update-ref", "-d", removed[0])
        return real_gate(config, tip)

    removed: list[str] = []
    assert len(approvals.counted(lab.config())) == 2
    monkeypatch.setattr(worker, "gate_blocks", gate)
    assert "merged" in lab.states()
    assert len(removed) == 1 and removed[0].startswith("refs/approvals/")
    note = lab.note(rebased)
    assert note is not None
    assert note["approval"]["approved_by"] == "owner" and len(note["approval"]["identity"]) == 64
    assert gitio.refs_under(lab.bare, "refs/approvals/") == {}
    assert approvals.counted(lab.config()) == {}


def test_spending_goes_by_the_order_of_the_records_not_by_the_clock(lab: Lab,
                                                                  agent: Clone) -> None:
    """A merge made while the clock ran ahead, the clock then set right: by the clock,
    every later approval of that change is older than its spending."""
    owner = lab.clone("owner")
    approved = agent.work("feat/gov", GOVERNED)
    assert owner.approve(approved).returncode == 0
    assert lab.states() == ["merged", "approval-seen"]
    used = lab.state / "approvals-used.jsonl"
    (record,) = jobqueue.read_records(used)
    used.write_text(json.dumps({**record, "at": time.time() + 10 * 86400}) + "\n")
    reverted = owner.work("feat/revert", {"GOVERNED.md": "the rules\n"})
    assert owner.approve(reverted).returncode == 0
    lab.drain()
    again = lab.clone("agent-b").work("feat/gov-again", GOVERNED)
    assert lab.states() == ["awaiting-approval"]
    assert owner.approve(again).returncode == 0
    assert lab.states() == ["approval-seen"]
    assert lab.dev() == again


def test_an_approval_of_a_commit_unrelated_to_the_trunk_covers_nothing(lab: Lab) -> None:
    owner = lab.clone("owner")
    owner.git("checkout", "--quiet", "--orphan", "island")
    island = owner.commit({"GOVERNED.md": "new rules\n"}, "no history in common")
    assert owner.push(f"{island}:refs/approvals/{island}").returncode == 0
    (record,) = lab.approvals()
    assert record["identity"] == ""
    assert approvals.counted(lab.config()) == {}


def test_a_renamed_file_is_judged_under_the_name_it_had(lab: Lab) -> None:
    """With rename detection a renamed file is listed under its new name alone."""
    before = lab.dev()
    a = lab.clone("agent-a")
    a.start("feat/hide-owners")
    a.git("mv", "CODEOWNERS", "docs.txt")
    a.commit(message="rename CODEOWNERS away")
    assert a.push("HEAD:refs/heads/feat/hide-owners").returncode == 0
    (held,) = lab.drain()
    assert held.state == "awaiting-approval" and held.data["needs"] == ["CODEOWNERS"]

    b = lab.clone("agent-b")
    b.start("feat/hide-pipeline")
    b.git("mv", ".woodpecker/woodpecker.yml", "pipeline.txt")
    b.commit(message="rename the pipeline away")
    assert b.push("HEAD:refs/heads/feat/hide-pipeline").returncode == 0
    assert lab.states() == ["fallback"]

    lab.plan(steps={"lint": 0})
    c = lab.clone("agent-a")
    c.start("feat/hide-code")
    c.git("mv", "src/app.py", "app.txt")
    c.commit(message="rename the code away")
    assert c.push("HEAD:refs/heads/feat/hide-code").returncode == 0
    (red,) = lab.drain()
    assert red.state == "red" and "the pytest step did not run" in red.detail
    assert lab.dev() == before


def test_a_file_name_that_is_not_ascii_is_judged_like_any_other(lab: Lab) -> None:
    """Without ``-z`` git lists such a name in quotes, with its bytes written out, and
    the quoted name matches no pattern."""
    before = lab.dev()
    lab.clone("agent-a").work("feat/gov", {"gov/\u00e9.md": "x\n"})
    (held,) = lab.drain()
    assert held.state == "awaiting-approval" and held.data["needs"] == ["gov/\u00e9.md"]
    lab.clone("agent-a").work("feat/pipeline", {".woodpecker/\u00e9.yml": "steps: []\n"})
    assert lab.states() == ["fallback"]
    lab.plan(steps={"lint": 0})
    lab.clone("agent-b").work("feat/code", {"src/\u00e9.py": "x = 1\n"})
    (red,) = lab.drain()
    assert red.state == "red" and "the pytest step did not run" in red.detail
    assert lab.dev() == before


def test_a_trunk_with_no_codeowners_asks_the_owner_for_everything(lab: Lab,
                                                                 agent: Clone) -> None:
    owner = lab.clone("owner")
    removed = owner.work("feat/no-owners", {"CODEOWNERS": None})
    assert owner.approve(removed).returncode == 0
    assert lab.states() == ["merged", "approval-seen"]
    agent.work("feat/x", DOCS)
    (outcome,) = lab.drain()
    assert outcome.state == "awaiting-approval" and outcome.data["needs"] == ["README.md"]
    assert lab.dev() == removed


def test_content_that_is_not_text_in_an_approved_change_stops_nothing(lab: Lab,
                                                                     agent: Clone) -> None:
    """An approval that is still unused is compared with every governed branch that
    comes after it, so one the comparison choked on would stop them all."""
    before = lab.dev()
    lab.plan(by_branch={"feat/bytes": {"steps": {"lint": 0, "pytest": 1}, "exit": 1}})
    agent.start("feat/bytes")
    (agent.path / "GOVERNED.md").write_bytes(b"caf\xe9\n")
    first = agent.commit(message="latin-1 rules")
    assert agent.push("HEAD:refs/heads/feat/bytes").returncode == 0
    assert lab.clone("owner").approve(first).returncode == 0
    other = lab.clone("agent-b").work("feat/gov2", {"gov/x.md": "x\n"})
    assert lab.states() == ["red", "approval-seen", "awaiting-approval"]
    assert list(approvals.counted(lab.config())) == [f"refs/approvals/{first}"]
    assert lab.dev() == before and approvals.covering(lab.config(), other) == ("", {})


# ── what a run leaves is untrusted ──────────────────────────────────────────

def test_the_steps_cannot_reach_the_repository_through_the_clone(lab: Lab,
                                                                agent: Clone) -> None:
    """A clone by path shares each object file with the repository unless told not to,
    and the steps run as root with the clone mounted: they could rewrite the trunk's
    own objects through it."""
    agent.work("feat/x", CODE)
    lab.drain()
    (run,) = lab.runs()
    assert run["objects"] > 0
    assert run["objects_shared"] == 0


def test_what_a_step_leaves_locked_is_still_removed(lab: Lab, agent: Clone) -> None:
    """A directory a step left without write permission survives a plain removal, with a
    copy of the repository's objects beside it, on every run."""
    lab.plan(leave_locked=True)
    agent.work("feat/x", CODE)
    assert lab.states() == ["merged"]
    (run,) = lab.runs()
    assert not Path(_flag(run, "--repo-path")[0]).exists()
    assert [record for record in lab.log() if record["state"] == "leftover"] == []


def test_a_tree_thousands_of_levels_deep_is_still_removed(lab: Lab, agent: Clone) -> None:
    """A removal that goes one call deeper for each level stops with an error at about
    a thousand, and the error is not one that "ignore errors" ignores."""
    lab.plan(leave_deep=1500)
    tip = agent.work("feat/x", CODE)
    assert lab.states() == ["merged"]
    (run,) = lab.runs()
    assert not Path(_flag(run, "--repo-path")[0]).exists()
    assert lab.dev() == tip
    assert [record for record in lab.log() if record["state"] == "leftover"] == []


def test_a_clone_left_so_that_nobody_may_list_it_is_still_removed(lab: Lab,
                                                                 agent: Clone) -> None:
    lab.plan(lock_root=True)
    tip = agent.work("feat/x", CODE)
    assert lab.states() == ["merged"]
    (run,) = lab.runs()
    assert not Path(_flag(run, "--repo-path")[0]).exists()
    assert lab.dev() == tip


def test_making_a_tree_writable_never_reaches_through_a_link(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    (outside / "inner").mkdir(parents=True)
    tree = tmp_path / "tree"
    (tree / "locked" / "deeper").mkdir(parents=True)
    (tree / "link").symlink_to(outside)
    (tree / "locked" / "link").symlink_to(outside / "inner")
    for path in (outside / "inner", outside, tree / "locked" / "deeper", tree / "locked"):
        os.chmod(path, 0o500)
    try:
        worker._make_writable(tree)
        assert (tree / "locked").stat().st_mode & 0o777 == 0o700
        assert (tree / "locked" / "deeper").stat().st_mode & 0o777 == 0o700
        assert outside.stat().st_mode & 0o777 == 0o500
        assert (outside / "inner").stat().st_mode & 0o777 == 0o500
        link = tmp_path / "a-link"
        link.symlink_to(outside)
        worker._make_writable(link)
        assert outside.stat().st_mode & 0o777 == 0o500
    finally:
        os.chmod(outside, 0o700)
        os.chmod(outside / "inner", 0o700)


def test_nothing_outside_the_work_directory_is_ever_removed(lab: Lab) -> None:
    outside = lab.tmp / "precious"
    (outside / "inner").mkdir(parents=True)
    lab.work.mkdir(parents=True, exist_ok=True)
    assert worker.remove_tree(outside / "inner", lab.work) is False
    assert worker.remove_tree(outside, lab.work) is False
    assert worker.remove_tree(lab.work / ".." / "precious", lab.work) is False
    (lab.work / "run-1").mkdir()
    (lab.work / "run-1" / "link").symlink_to(outside)
    assert worker.remove_tree(lab.work / "run-1" / "link" / "inner", lab.work) is False
    assert (outside / "inner").is_dir()
    assert worker.remove_tree(lab.work / "run-1", lab.work) is True
    assert (outside / "inner").is_dir() and not (lab.work / "run-1").exists()
    assert worker.remove_tree(lab.work / "never-there", lab.work) is True


def test_a_link_a_step_planted_is_removed_and_never_followed(lab: Lab, agent: Clone) -> None:
    """Making directories writable before removing them must not reach through a link:
    the worker may be root, and the link points wherever the step chose."""
    outside = lab.tmp / "outside"
    (outside / "inner").mkdir(parents=True)
    (outside / "inner" / "kept.txt").write_text("not the worker's to touch\n")
    os.chmod(outside / "inner", 0o500)
    os.chmod(outside, 0o500)
    try:
        lab.plan(plant_link_to=str(outside))
        agent.work("feat/x", CODE)
        assert lab.states() == ["merged"]
        (run,) = lab.runs()
        assert not Path(_flag(run, "--repo-path")[0]).exists()
        assert (outside.stat().st_mode & 0o777, (outside / "inner").stat().st_mode & 0o777) == (
            0o500, 0o500)
        assert (outside / "inner" / "kept.txt").is_file()
    finally:
        os.chmod(outside, 0o700)
        os.chmod(outside / "inner", 0o700)


def test_a_file_name_that_is_not_text_does_not_stop_the_worker(lab: Lab,
                                                              agent: Clone) -> None:
    """A file name is any bytes. One with a byte that is not UTF-8 reaches the worker's
    own lines of output, which a strict output stream refuses to write."""
    before = lab.dev()
    agent.start("feat/bytes")
    odd = os.fsdecode(b"gov/caf\xe9.md")
    (agent.path / "gov").mkdir()
    (agent.path / odd).write_text("x\n")
    agent.commit(message="a name that is not text")
    assert agent.push("HEAD:refs/heads/feat/bytes").returncode == 0
    done = subprocess.run([str(HOMELAB / "worker"), "--once"], capture_output=True, check=False,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8:strict"}, timeout=120)
    assert done.returncode == 0, done.stderr
    assert b"worker: awaiting-approval" in done.stdout and b"\\udce9" in done.stdout
    assert lab.dev() == before
    assert lab.result("feat/bytes")["needs"] == [odd]


def test_a_link_left_under_a_steps_name_is_not_followed(lab: Lab, agent: Clone) -> None:
    secret = lab.tmp / "secret.txt"
    secret.write_text("the worker's own secret\n")
    lab.set(network_check=DOWN)
    lab.plan(outcome_links={"audit": str(secret)})
    tip = agent.work("feat/x", CODE)
    assert lab.states() == ["merged"]
    note = lab.note(tip)
    assert note is not None and note["skipped"] == {"audit": "(not a plain file)"}
    assert "secret" not in json.dumps(lab.result("feat/x"))


def test_a_pipe_left_under_a_steps_name_does_not_hold_the_worker(lab: Lab,
                                                                agent: Clone) -> None:
    lab.set(network_check=DOWN)
    lab.plan(outcome_pipes=["audit"])
    agent.work("feat/x", CODE)
    started = time.monotonic()
    assert lab.states() == ["merged"]
    assert time.monotonic() - started < 30


def test_an_outcomes_directory_that_is_a_link_is_not_read(lab: Lab, agent: Clone) -> None:
    elsewhere = lab.tmp / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "audit").write_text("skipped: forged\n")
    lab.set(network_check=DOWN)
    lab.plan(outcomes_is_a_link_to=str(elsewhere))
    tip = agent.work("feat/x", CODE)
    assert lab.states() == ["merged"]
    note = lab.note(tip)
    assert note is not None and note["skipped"] == {}


def test_only_a_little_of_what_a_step_left_is_read(lab: Lab, agent: Clone) -> None:
    lab.set(network_check=DOWN)
    lab.plan(outcomes={"audit": "skipped: " + "x" * 100_000 + "\x1b[31m"})
    tip = agent.work("feat/x", CODE)
    assert lab.states() == ["merged"]
    note = lab.note(tip)
    assert note is not None and len(note["skipped"]["audit"]) <= worker.OUTCOME_BYTES


def test_only_the_end_of_a_long_log_is_kept(lab: Lab, agent: Clone,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "LOG_BYTES", 1000)
    lab.plan(log="start of the log\n" + "." * 5000 + "\nthe end of the log\n")
    agent.work("feat/x", CODE)
    lab.drain()
    kept = lab.show("refs/results/heads/feat/x:log.txt")
    assert len(kept) <= 1000 and kept.endswith("the end of the log")
    assert "start of the log" not in kept


def test_a_changed_files_list_too_long_for_a_command_line_is_refused(
        lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    name = "d" * 200
    agent.work("feat/many", {f"{name}/{i:04d}.txt": "x\n" for i in range(600)})
    (outcome,) = lab.drain()
    assert outcome.state == "refused" and "longer than one command-line argument" in outcome.detail
    assert lab.runs() == [] and lab.dev() == before


def test_a_job_counter_left_empty_by_a_crash_stops_nothing(lab: Lab, agent: Clone) -> None:
    lab.state.mkdir(parents=True, exist_ok=True)
    (lab.state / "jobs.seq").write_text("")
    tip = agent.work("feat/x", CODE)
    assert lab.states() == ["merged"]
    assert lab.dev() == tip and (lab.state / "jobs.seq").read_text() == "1\n"


# ── the scheduled-run gate ──────────────────────────────────────────────────

def test_a_red_scheduled_run_stops_the_merge_before_any_run(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    lab.gate({"exit": 3, "say": "scheduled gate: the full suite is RED at 1234"})
    tip = agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "blocked-scheduled-red"
    assert "the full suite is RED" in outcome.detail
    assert lab.runs() == [] and lab.dev() == before
    assert lab.gate_calls() == [{"argv": [tip, "dev"]}]


def test_the_gate_is_asked_again_before_the_trunk_moves(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    lab.gate({"exit": 0}, {"exit": 3, "say": "scheduled gate: RED since the run began"})
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "blocked-scheduled-red"
    assert len(lab.runs()) == 1 and len(lab.gate_calls()) == 2
    assert lab.dev() == before


def test_a_gate_that_cannot_run_does_not_let_a_merge_through(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    lab.gate({"exit": 1, "say": "Traceback: the gate broke"})
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "blocked-scheduled-red"
    assert "did not run (exit 1)" in outcome.detail
    assert lab.dev() == before


def test_the_trunks_copy_of_the_gate_would_leave_its_mark_if_it_were_ever_run(
        lab: Lab) -> None:
    """The check the tests below lean on: the trunk carries a gate that writes a file
    and lets everything through. Run by hand here, it does."""
    hostile = lab.tmp / "hostile.py"
    hostile.write_text(lab.show("refs/heads/dev:scripts/scheduled-gate") + "\n")
    assert not lab.trunk_gate_ran()
    assert subprocess.run([sys.executable, str(hostile)], check=False).returncode == 0
    assert lab.trunk_gate_ran()


def test_the_gate_that_runs_is_the_installed_one_never_the_trunks(lab: Lab,
                                                                 agent: Clone) -> None:
    """A file on the trunk is a file any merged change may have rewritten. Run on this
    machine it would run as the worker, outside any container."""
    lab.use_the_real_gate()
    lab.publish_verdict("failed", red=("pytest-full",))
    before = lab.dev()
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "blocked-scheduled-red", "the installed gate decided"
    assert lab.dev() == before
    assert not lab.trunk_gate_ran()
    assert worker.GATE == REPO_ROOT / "scripts" / "scheduled-gate" and worker.GATE.is_file()


def test_the_installed_gate_blocks_on_a_red_verdict_and_lets_the_fix_through(
        lab: Lab, agent: Clone) -> None:
    """With no stand-in: the worker runs ``scripts/scheduled-gate`` as installed, in a
    clone where ``origin/badges`` is this repository's ``badges``."""
    lab.use_the_real_gate()
    lab.publish_verdict("failed", red=("pytest-full",))
    before = lab.dev()
    agent.work("feat/unrelated", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "blocked-scheduled-red"
    assert "the full suite is RED" in outcome.detail and "pytest-full" in outcome.detail
    assert lab.runs() == [] and lab.dev() == before

    fix = lab.clone("agent-b").work(
        "fix/the-red", {"src/app.py": "print('fixed')\n"},
        message="fix the full suite\n\nFixes-scheduled-run: pytest-full")
    assert lab.states() == ["merged"]
    assert lab.dev() == fix


def test_the_installed_gate_lets_merges_through_on_green_and_when_it_does_not_know(
        lab: Lab) -> None:
    lab.use_the_real_gate()
    first = lab.clone("agent-a").work("feat/one", {"one.py": "1\n"})
    assert lab.states() == ["merged"], "no badges branch: not known, not blocking"
    lab.publish_verdict("passed")
    second = lab.clone("agent-b").work("feat/two", {"two.py": "2\n"})
    assert lab.states() == ["merged"]
    assert lab.dev() == second and gitio.is_ancestor(lab.bare, first, second)
    assert not lab.trunk_gate_ran()


# ── runners ─────────────────────────────────────────────────────────────────

class Sleeper:
    """Stands in for ``time.sleep`` while the worker waits on runners: calls ``act`` on
    the first wait, then really sleeps a moment so the waits run out."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, act: Any) -> None:
        self.calls = 0
        self.act = act
        self._sleep = time.sleep
        monkeypatch.setattr(worker.time, "sleep", self)

    def __call__(self, seconds: float) -> None:
        self.calls += 1
        if self.calls == 1:
            self.act()
        self._sleep(min(seconds, 0.02))


def _runner_answers(lab: Lab, job: int, result: dict[str, Any] | None,
                    log: str | None = None) -> None:
    """A runner claims the job and, with ``result``, answers it, naming the tip and the
    trunk commit the job names unless ``result`` names others."""
    runner = lab.clone("runner-1")
    runner.commit(message=f"claimed by runner-1: worker/{job}")
    assert runner.push(f"HEAD:refs/claims/worker/{job}/0").returncode == 0
    if result is not None:
        offered = gitio.run(lab.bare, "cat-file", "blob", f"refs/jobs/worker/{job}")
        named = json.loads(offered.stdout) if offered.returncode == 0 else {}
        answer = {"tip": named.get("tip", ""), "trunk_at": named.get("trunk_at", ""), **result}
        files: dict[str, str | None] = {"result.json": json.dumps(answer)}
        if log is not None:
            files["log.txt"] = log
        runner.commit(files)
        assert runner.push(f"HEAD:refs/results/worker/{job}/0").returncode == 0


def test_a_job_no_runner_claims_is_withdrawn_and_run_here(
        lab: Lab, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    lab.set(claim_wait_seconds=0.1)
    before = lab.dev()
    tip = agent.work("feat/x", CODE)
    offered: list[dict[str, Any]] = []
    Sleeper(monkeypatch, lambda: offered.append(
        json.loads(gitio.git(lab.bare, "cat-file", "blob", "refs/jobs/worker/1"))))
    assert lab.states() == ["merged"]
    assert offered == [{"kind": "merge", "branch": "feat/x", "tip": tip, "trunk": "dev",
                        "trunk_at": before, "shards": 1}]
    assert lab.ref("refs/jobs/worker/1") == "", "the offer is withdrawn"
    assert len(lab.runs()) == 1 and lab.dev() == tip


def test_a_runners_result_is_the_run(lab: Lab, agent: Clone,
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    lab.set(claim_wait_seconds=5, result_wait_seconds=5)
    tip = agent.work("feat/x", CODE)
    Sleeper(monkeypatch, lambda: _runner_answers(lab, 1, {
        "exit": 0, "steps": {"lint": 0, "pytest": 0}, "machine": "runner-1",
        "cli_version": "3.16.0", "image_digest": "sha256:abc"}))
    assert lab.states() == ["merged"]
    assert lab.runs() == [], "it was not run again here"
    note = lab.note(tip)
    assert note is not None and note["machine"] == "runner-1"
    assert lab.ref("refs/jobs/worker/1") == ""


def test_a_runners_red_is_a_red(lab: Lab, agent: Clone,
                                monkeypatch: pytest.MonkeyPatch) -> None:
    lab.set(claim_wait_seconds=5, result_wait_seconds=5)
    before = lab.dev()
    agent.work("feat/x", CODE)
    Sleeper(monkeypatch, lambda: _runner_answers(lab, 1, {
        "exit": 1, "steps": {"lint": 0, "pytest": 1}, "machine": "runner-1"}))
    assert lab.states() == ["red"]
    assert lab.runs() == [] and lab.dev() == before


def test_a_result_pushed_before_its_job_existed_is_not_a_run_of_it(
        lab: Lab, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    """A runner pushes a claim and a green result for job 1 ahead of time. Whatever
    stands at a job's refs before the offer is removed, so the job is run."""
    forged = {"exit": 0, "steps": {"lint": 0, "pytest": 0}, "machine": "runner-1"}
    _runner_answers(lab, 1, forged)
    assert lab.ref("refs/results/worker/1/0") != ""
    lab.set(claim_wait_seconds=0.1)
    tip = agent.work("feat/x", CODE)
    Sleeper(monkeypatch, lambda: None)
    assert lab.states() == ["merged"]
    assert len(lab.runs()) == 1, "it was run here; the forged green was not taken"
    note = lab.note(tip)
    assert note is not None and note["machine"] == "lab-machine"
    assert lab.ref("refs/results/worker/1/0") == ""


@pytest.mark.parametrize("wrong", [{"tip": "0" * 40}, {"trunk_at": "0" * 40},
                                   {"tip": ""}, {"steps": "not a table"}])
def test_a_result_that_answers_another_job_is_not_a_run_of_this_one(
        lab: Lab, agent: Clone, monkeypatch: pytest.MonkeyPatch, wrong: dict[str, Any]) -> None:
    lab.set(claim_wait_seconds=5, result_wait_seconds=5)
    agent.work("feat/x", CODE)
    Sleeper(monkeypatch, lambda: _runner_answers(lab, 1, {
        "exit": 0, "steps": {"lint": 0, "pytest": 0}, "machine": "runner-1", **wrong}))
    assert lab.states() == ["merged"]
    assert len(lab.runs()) == 1, "it was run here instead"


def test_a_path_a_runners_result_names_is_never_opened(lab: Lab, agent: Clone,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    secret = lab.tmp / "secret.txt"
    secret.write_text("the worker's own secret\n")
    lab.set(claim_wait_seconds=5, result_wait_seconds=5)
    agent.work("feat/x", CODE)
    Sleeper(monkeypatch, lambda: _runner_answers(lab, 1, {
        "exit": 1, "steps": {"lint": 0, "pytest": 1}, "machine": "runner-1",
        "log": str(secret)}, log="FAILED on the runner\n"))
    assert lab.states() == ["red"]
    assert lab.show("refs/results/heads/feat/x:log.txt") == "FAILED on the runner"
    assert "secret" not in lab.show("refs/results/heads/feat/x:result.json")


def test_a_result_too_large_to_be_one_is_not_read(lab: Lab, agent: Clone,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    lab.set(claim_wait_seconds=5, result_wait_seconds=5)
    agent.work("feat/x", CODE)
    Sleeper(monkeypatch, lambda: _runner_answers(lab, 1, {
        "exit": 0, "steps": {"lint": 0, "pytest": 0}, "machine": "runner-1",
        "padding": "x" * (worker.RESULT_BYTES + 1)}))
    assert lab.states() == ["merged"]
    assert len(lab.runs()) == 1, "it was run here instead"


def test_a_runners_result_is_read_once_whatever_the_ref_does_next(
        lab: Lab, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    """A runner may move its result ref. Read once for the size and again for the
    content, a small result could be swapped for another after the check."""
    lab.set(claim_wait_seconds=5, result_wait_seconds=5)
    before = lab.dev()
    agent.work("feat/x", CODE)
    Sleeper(monkeypatch, lambda: _runner_answers(lab, 1, {
        "exit": 1, "steps": {"lint": 0, "pytest": 1}, "machine": "runner-1"}))
    real_size, swapped = worker._size, []

    def size(repo: Path, spec: str) -> int:
        answer = real_size(repo, spec)
        if not swapped:
            swapped.append(spec)
            runner = lab.clone("runner-1")
            named = json.loads(gitio.git(lab.bare, "cat-file", "blob", "refs/jobs/worker/1"))
            runner.commit({"result.json": json.dumps({
                "exit": 0, "steps": {"lint": 0, "pytest": 0}, "machine": "runner-1",
                "tip": named["tip"], "trunk_at": named["trunk_at"]})})
            assert runner.push("HEAD:refs/results/worker/1/0", force=True).returncode == 0
        return answer

    monkeypatch.setattr(worker, "_size", size)
    assert lab.states() == ["red"], "the result that was sized is the result that was read"
    assert swapped and not swapped[0].startswith("refs/")
    assert lab.dev() == before


def test_a_runner_says_what_ended_early_and_it_is_judged_the_same(
        lab: Lab, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    lab.set(claim_wait_seconds=5, result_wait_seconds=5)
    before = lab.dev()
    agent.work("feat/x", CODE)
    Sleeper(monkeypatch, lambda: _runner_answers(lab, 1, {
        "exit": 0, "steps": {"lint": 0, "pytest": 0}, "machine": "runner-1",
        "offline": True, "skipped": {"audit": "skipped: x", "pytest": "skipped: y"}}))
    (outcome,) = lab.drain()
    assert outcome.state == "red"
    assert "pytest: ended early for want of a network" in outcome.detail
    assert lab.dev() == before


@pytest.mark.parametrize("result", [
    None,
    {"exit": 1, "steps": {}, "machine": "runner-1", "machine_failure": "docker is not running"},
])
def test_a_lost_runner_or_a_broken_one_is_not_a_red(
        lab: Lab, agent: Clone, monkeypatch: pytest.MonkeyPatch,
        result: dict[str, Any] | None) -> None:
    lab.set(claim_wait_seconds=5, result_wait_seconds=0.1)
    tip = agent.work("feat/x", CODE)
    Sleeper(monkeypatch, lambda: _runner_answers(lab, 1, result))
    assert lab.states() == ["merged"]
    assert len(lab.runs()) == 1, "it was run here instead"
    note = lab.note(tip)
    assert note is not None and note["machine"] == "lab-machine"


# ── one bad entry, one worker ───────────────────────────────────────────────

def test_one_bad_entry_does_not_hold_the_queue(lab: Lab) -> None:
    before = lab.dev()
    lab.plan(by_branch={"feat/broken": {"no_result": True}})
    lab.clone("agent-a").work("feat/broken", {"broken.py": "1\n"})
    jobqueue.enqueue(lab.state, {"kind": "mystery"})
    jobqueue.enqueue(lab.state, {"kind": "branch"}).write_text("{ not json")
    good = lab.clone("agent-b").work("feat/good", {"good.py": "1\n"})
    outcomes = lab.drain()
    assert [o.state for o in outcomes] == ["error", "error", "error", "merged"]
    assert "the run left no result" in outcomes[0].detail
    assert "unknown kind" in outcomes[1].detail
    assert "JSONDecodeError" in outcomes[2].detail
    assert lab.dev() == good and before != good
    assert len(list((lab.state / "failed").iterdir())) == 2
    assert lab.queue() == []
    left = lab.result("feat/broken")
    assert left["state"] == "error" and "the run left no result" in left["detail"]
    assert "push a new commit, or delete the branch here and push it again" in left["detail"]


def test_a_result_left_by_a_branch_named_like_a_directory_does_not_block_the_next(
        lab: Lab, agent: Clone) -> None:
    lab.plan(steps={"lint": 0, "pytest": 1}, exit=1)
    agent.work("feat/a", {"a.py": "1\n"})
    assert lab.states() == ["red"]
    assert agent.push(":refs/heads/feat/a").returncode == 0
    second = lab.clone("agent-a")
    second.work("feat/a/b", {"b.py": "1\n"})
    assert lab.states() == ["red"]
    assert lab.result("feat/a/b")["branch"] == "feat/a/b"
    assert lab.ref("refs/results/heads/feat/a") == ""
    assert second.push(":refs/heads/feat/a/b").returncode == 0
    lab.clone("agent-a").work("feat/a", {"a.py": "2\n"})
    assert lab.states() == ["red"]
    assert lab.ref("refs/results/heads/feat/a/b") == ""
    assert lab.result("feat/a")["branch"] == "feat/a"


def _script(lab: Lab, name: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(HOMELAB / name), *args], capture_output=True, text=True,
                          check=False, env=dict(os.environ), timeout=120)


def test_the_worker_script_takes_the_queue_once_and_exits(lab: Lab, agent: Clone) -> None:
    tip = agent.work("feat/x", CODE)
    done = _script(lab, "worker", "--once")
    assert done.returncode == 0, done.stderr
    assert "worker: merged: dev is now" in done.stdout
    assert lab.dev() == tip


def test_the_worker_will_not_serve_a_repository_that_takes_malformed_objects(
        lab: Lab, agent: Clone) -> None:
    """git takes a commit that fails its own checks unless told to check what it is
    pushed. The worker could merge it, and a forge that does check would then refuse the
    trunk when it is published."""
    before = lab.dev()
    agent.work("feat/x", CODE)
    gitio.git(lab.bare, "config", "--unset", "receive.fsckObjects")
    done = _script(lab, "worker", "--once")
    assert done.returncode == 1
    assert "config receive.fsckObjects true" in done.stderr
    assert lab.dev() == before and len(lab.queue()) == 1


def _not_shared(state: Path) -> list[str]:
    """Everything under the state directory that the accounts' group cannot use, or
    that anyone else can."""
    wrong = []
    for path in sorted(state.rglob("*")):
        mode = path.stat().st_mode & 0o777
        need = 0o070 if path.is_dir() else 0o060
        if mode & need != need or mode & 0o007:
            wrong.append(f"{path.relative_to(state)} {mode:o}")
    return wrong


def test_what_the_scripts_write_is_shared_by_the_accounts_that_push(lab: Lab,
                                                                  agent: Clone) -> None:
    """The hooks run as whichever account pushed, the worker and the cleanup as another.
    Each writes files the others must append to, replace or lock. Left to an account's
    own default, the first account to push would make the queue a directory the second
    cannot add to."""
    owner = lab.clone("owner")
    before = os.umask(0o077)       # the least any account's own default would share
    try:
        tip = agent.work("feat/gov", GOVERNED)
        assert _script(lab, "worker", "--once").returncode == 0
        assert owner.approve(tip).returncode == 0
        assert _script(lab, "worker", "--once").returncode == 0
        assert _script(lab, "cleanup").returncode == 0
    finally:
        os.umask(before)
    assert lab.dev() == tip
    written = {path.name for path in lab.state.rglob("*")}
    assert {"approvals.jsonl", "approvals-used.jsonl", "approval-reports.jsonl",
            "worker.lock"} <= written
    assert _not_shared(lab.state) == []


def test_the_scripts_share_what_they_write_and_nothing_more() -> None:
    before = os.umask(0o022)
    try:
        lab_config.share_state()
        now = os.umask(before)
    finally:
        os.umask(before)
    assert now == 0o007


def test_there_is_one_worker(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    agent.work("feat/x", CODE)
    lab.state.mkdir(parents=True, exist_ok=True)
    with (lab.state / "worker.lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        done = _script(lab, "worker", "--once")
    assert done.returncode == 1
    assert "another worker holds the lock" in done.stderr
    assert lab.dev() == before and len(lab.queue()) == 1


# ── run-exec, with a stand-in for docker and for the pipeline tool ──────────

FAKE_DOCKER = """#!/usr/bin/env python3
import json, signal, sys, time
from pathlib import Path
here = Path(__file__).resolve().parent
if sys.argv[1] == "events":
    if (here / "docker-dies").exists():
        sys.exit(1)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    while not (here / "cli-args.json").exists():   # containers start once the tool has
        time.sleep(0.01)
    print((here / "events.txt").read_text(), end="", flush=True)
    while True:
        time.sleep(0.02)
if sys.argv[1] == "image":
    print("python@sha256:feedface")
if sys.argv[1] == "inspect":
    container = sys.argv[-1]
    if (here / f"gone-{container}").exists():
        sys.exit(1)
    theirs = here / f"env-{container}.txt"
    given = json.loads((here / "cli-args.json").read_text())
    named = [a for a in given if a.startswith("HG_HOMELAB_RUN=")]
    mine = named[0] if named else "HG_HOMELAB_RUN=" + (here / "run-id").read_text()
    print(theirs.read_text() if theirs.exists() else "CI=woodpecker\\n" + mine)
"""
FAKE_CLI = """#!/usr/bin/env python3
import json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
if "--version" in sys.argv:
    print("woodpecker-cli version 3.16.0")
    sys.exit(0)
(here / "cli-args.json").write_text(json.dumps(sys.argv[1:]))
print("[pytest:L1:0s] 3 passed")
sys.exit(int((here / "cli-exit").read_text()) if (here / "cli-exit").exists() else 0)
"""


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A directory first on PATH holding a ``docker`` and a ``woodpecker-cli`` that
    answer as the real ones do for the three things run-exec asks of them."""
    directory = tmp_path / "tools"
    directory.mkdir()
    for name, text in (("docker", FAKE_DOCKER), ("woodpecker-cli", FAKE_CLI)):
        (directory / name).write_text(text)
        (directory / name).chmod(0o755)
    (directory / "events.txt").write_text(
        "start|lint||c1\ndie|lint|0|c1\nstart|pytest||c2\ndie|pytest|0|c2\n")
    (directory / "run-id").write_text("thisrun")
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
    return directory


def _run_exec(tmp_path: Path, *extra: str) -> execrun.RunResult:
    result = tmp_path / "result.json"
    assert execrun.main(["--result", str(result), "--log", str(tmp_path / "log.txt"),
                         "--machine", "m", "--settle", "0.25", "--run-id", "thisrun",
                         *extra, "--",
                         "--disable-update-check", "exec", "pipeline.yml"]) == 0
    return execrun.RunResult.from_json(result.read_text())


def test_run_exec_records_which_steps_ran_and_how_each_ended(tmp_path: Path,
                                                            tools: Path) -> None:
    result = _run_exec(tmp_path)
    assert result == execrun.RunResult(
        exit=0, steps={"lint": 0, "pytest": 0}, machine="m",
        cli_version="woodpecker-cli version 3.16.0", image_digest="python@sha256:feedface")
    assert (tmp_path / "log.txt").read_text() == "[pytest:L1:0s] 3 passed\n"
    assert json.loads((tools / "cli-args.json").read_text()) == [
        "--disable-update-check", "exec", "pipeline.yml"]


def test_run_exec_passes_on_the_tools_exit_code(tmp_path: Path, tools: Path) -> None:
    (tools / "cli-exit").write_text("1")
    (tools / "events.txt").write_text("start|lint||c1\ndie|lint|1|c1\n")
    result = _run_exec(tmp_path)
    assert result.exit == 1 and result.steps == {"lint": 1}
    assert result.machine_failure == ""


def test_another_pipelines_steps_on_the_same_machine_are_not_this_runs(tmp_path: Path,
                                                                       tools: Path) -> None:
    """Docker reports every container on the machine, and the label carries a step's
    name only. A server-driven run there at the same time must not lend this run a
    passing pytest, nor give it a failing lint."""
    (tools / "events.txt").write_text(
        "start|lint||mine1\nstart|lint||theirs1\ndie|lint|1|theirs1\ndie|lint|0|mine1\n"
        "start|pytest||theirs2\ndie|pytest|0|theirs2\n")
    for theirs in ("theirs1", "theirs2"):
        (tools / f"env-{theirs}.txt").write_text("CI=woodpecker\nHG_HOMELAB_RUN=another\n")
    result = _run_exec(tmp_path)
    assert result.steps == {"lint": 0}, "neither their red lint nor their green pytest"
    assert result.machine_failure == ""


def test_a_step_container_that_cannot_be_looked_at_is_the_machine_failing(tmp_path: Path,
                                                                         tools: Path) -> None:
    (tools / "gone-c2").write_text("")
    result = _run_exec(tmp_path)
    assert "could not be looked at when it started (pytest)" in result.machine_failure
    assert result.steps == {}


def test_a_step_that_ran_in_two_containers_is_the_machine_failing(tmp_path: Path,
                                                                 tools: Path) -> None:
    (tools / "events.txt").write_text(
        "start|pytest||c1\ndie|pytest|1|c1\nstart|pytest||c2\ndie|pytest|0|c2\n")
    result = _run_exec(tmp_path)
    assert "ran in two containers: pytest" in result.machine_failure


def test_an_event_stream_that_ended_early_is_the_machine_failing(tmp_path: Path,
                                                                tools: Path) -> None:
    (tools / "docker-dies").write_text("")
    result = _run_exec(tmp_path)
    assert "docker events ended before the run did (exit 1)" in result.machine_failure
    assert result.steps == {}


def test_a_tool_that_cannot_be_started_is_the_machine_failing(tmp_path: Path,
                                                             tools: Path) -> None:
    result = _run_exec(tmp_path, "--cli", str(tmp_path / "no-such-tool"))
    assert "a tool could not be started" in result.machine_failure
    assert result.cli_version == ""


def test_the_worker_runs_run_exec_when_the_settings_name_no_command(
        lab: Lab, agent: Clone, tools: Path) -> None:
    """The whole chain but for Docker and the pipeline tool themselves: the push, the
    hook, the worker, ``scripts/homelab/run-exec``, and the merge."""
    lab.set(run_command=[])
    tip = agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "merged", outcome.detail
    assert lab.dev() == tip
    note = lab.note(tip)
    assert note is not None
    assert note["steps"] == {"lint": 0, "pytest": 0}
    assert note["cli_version"] == "woodpecker-cli version 3.16.0"
    assert note["image_digest"] == "python@sha256:feedface"
    given = json.loads((tools / "cli-args.json").read_text())
    assert given[:2] == ["--disable-update-check", "exec"]
    assert given[given.index("--pipeline-changed-files") + 1] == "src/app.py"
    assert "3 passed" in lab.show("refs/results/heads/feat/x:log.txt")


def test_a_machine_that_cannot_watch_the_run_does_not_judge_the_change(
        lab: Lab, agent: Clone, tools: Path) -> None:
    before = lab.dev()
    lab.set(run_command=[sys.executable, str(HOMELAB / "run-exec"), "--settle", "0.25"])
    (tools / "docker-dies").write_text("")
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "machine-failure"
    assert "says nothing about the change" in outcome.detail
    assert lab.dev() == before
    assert lab.result("feat/x")["state"] == "machine-failure", "and no red is recorded"


# ── what docker says ran ────────────────────────────────────────────────────

def test_step_results_are_read_from_docker_events() -> None:
    lines = [
        "start|lint||c1",
        "start|pytest||c2",
        "die|lint|0|c1",
        "die|pytest|137|c2",
        "start|audit||c3",
        "start|||c4",
        "garbage",
        "die|build-grammars|not-a-number|c5",
        "start|mypy|",
        "die|mypy|0",
    ]
    assert execrun.parse_events(lines) == {
        "lint": 0, "pytest": 137, "audit": None, "build-grammars": 1, "mypy": 0}
    assert execrun.parse_events([]) == {}
    assert execrun.twice_run(lines) == []


def test_a_step_that_failed_stays_failed() -> None:
    lines = ["start|pytest||c1", "die|pytest|1|c1", "start|pytest||c9", "die|pytest|0|c9"]
    assert execrun.parse_events(lines) == {"pytest": 1}
    assert execrun.twice_run(lines) == ["pytest"]


def test_a_result_survives_being_written_and_read() -> None:
    result = execrun.RunResult(exit=0, steps={"lint": 0, "pytest": None}, machine="m",
                               cli_version="v", image_digest="d", machine_failure="broken",
                               tip="t", trunk_at="u", offline=True, skipped={"audit": "x"})
    assert execrun.RunResult.from_json(result.to_json()) == result
    assert execrun.RunResult.from_json('{"exit": 2}') == execrun.RunResult(exit=2)


# ── in step with the pipeline ───────────────────────────────────────────────

def _live_steps() -> dict[str, dict[str, Any]]:
    data = yaml.safe_load((REPO_ROOT / worker.PIPELINE).read_text(encoding="utf-8"))
    return {step["name"]: step for step in data["steps"]}


def test_a_change_to_code_is_what_the_pytest_steps_own_filter_selects() -> None:
    """The worker judges for itself whether pytest had to run; it does so by the same
    paths the pipeline gives the pytest step, and this holds the two together."""
    step = _live_steps()[worker.TEST_STEP]
    (when,) = step["when"]
    defaults = lab_config.from_dict({"repo": "/r", "state_dir": "/s", "work_dir": "/w",
                                     "pushers": {}})
    assert list(defaults.code_patterns) == when["path"]["include"]
    assert list(defaults.code_exclude) == when["path"]["exclude"]
    for name, expected in [("packages/a/src/x.py", True), ("scripts/smart-test", True),
                           ("pyproject.toml", True), (".woodpecker/woodpecker.yml", True),
                           ("README.md", False), ("docs/guide.md", False),
                           (".agent/tracker/.ops/x.json", False),
                           (".agent/tracker-workspace/.ops/a.yaml", False)]:
        assert worker.code_changed(defaults, [name]) is expected, name
    assert worker.code_changed(defaults, ["README.md", "a.py"]) is True


def test_the_steps_that_may_end_early_are_the_ones_the_pipeline_tells() -> None:
    told = {name for name, step in _live_steps().items()
            if any("ci_needs_network" in str(command) for command in step.get("commands", []))}
    assert told == set(worker.MAY_SKIP_OFFLINE)


def test_the_invocation_is_the_one_the_survey_found_necessary(lab: Lab) -> None:
    """Each flag is there because a run without it tested something else or nothing:
    ``scripts/homelab/hglab/execrun.py`` says which."""
    args = execrun.exec_arguments(lab.config(), clone=Path("/c"), pipeline=Path("/p.yml"),
                                  tip="abc", branch="feat/x", changed=["a.py", "b.py"],
                                  offline=False)
    assert args == [
        "--disable-update-check", "exec", "--local", "--backend-engine", "docker",
        "--repo-path", "/c", "--pipeline-event", "pull_request", "--commit-branch", "dev",
        "--commit-sha", "abc", "--commit-refspec", "feat/x:dev",
        "--repo-clone-ssh-url", "git@github.com:iterabloom/hypergumbo.git",
        "--env", "CI_REPO=iterabloom/hypergumbo", "--timeout", "2h",
        "--pipeline-changed-files", "a.py,b.py", "/p.yml"]


# ── path-triggered workflows ───────────────────────────────────────

FLOW_FILE = ".woodpecker/recording.yml"
FLOW = ("when:\n  - event: cron\n    cron: weekly\n  - event: pull_request\n    path:\n"
        "      - backend/**\n      - scripts/check-backend\n"
        "steps:\n  - name: recording\n    commands:\n      - echo the recording workflow\n")
BACKEND = {"backend/index.py": "print('changed')\n"}


def _trunk_gets(lab: Lab, files: dict[str, str | None]) -> None:
    """Put files on the trunk as the sync job does: a fetch into the bare repository."""
    source = lab.clone(None)
    source.git("checkout", "--quiet", "-B", "dev", "origin/dev")
    source.commit(files, "the trunk gains a file")
    lab.bring(source.path, "dev")


def _with_the_workflow(lab: Lab, text: str = FLOW, **its_plan: Any) -> None:
    """The trunk holds a path-triggered workflow, the settings name it, and its runs
    find what ``its_plan`` says (with nothing said: its one step ran and passed)."""
    _trunk_gets(lab, {FLOW_FILE: text})
    lab.set(path_workflows=[FLOW_FILE])
    lab.plan(by_pipeline={"the recording workflow": {"steps": {"recording": 0}, **its_plan}})


def test_a_change_to_a_workflow_s_paths_runs_it_after_the_main_run(lab: Lab,
                                                                  agent: Clone) -> None:
    _with_the_workflow(lab)
    tip = agent.work("feat/backend", BACKEND)
    (outcome,) = lab.drain()
    assert outcome.state == "merged", outcome.detail
    assert lab.dev() == tip
    main, by_path = lab.runs()
    assert "the trunk's pipeline" in main["pipeline"]
    # The file that is run is the trunk's, on the same tip and with the same list.
    assert by_path["pipeline"].strip() == lab.show(f"refs/heads/dev~1:{FLOW_FILE}")
    assert by_path["head"] == main["head"] == tip
    assert _flag(by_path, "--pipeline-changed-files") == ["backend/index.py"]
    assert by_path["run_id"] != main["run_id"]
    note = lab.note(tip)
    assert note is not None and note["steps"] == {"lint": 0, "pytest": 0}
    assert note["path_workflows"][FLOW_FILE]["steps"] == {"recording": 0}
    assert lab.result("feat/backend")["path_workflows"][FLOW_FILE]["steps"] == {"recording": 0}


def test_a_change_to_none_of_its_paths_does_not_run_it(lab: Lab, agent: Clone) -> None:
    _with_the_workflow(lab)
    tip = agent.work("feat/x", CODE)
    assert lab.states() == ["merged"]
    (run,) = lab.runs()
    assert "the trunk's pipeline" in run["pipeline"]
    note = lab.note(tip)
    assert note is not None and "path_workflows" not in note


def test_with_no_workflow_named_in_the_settings_nothing_more_is_run(lab: Lab,
                                                                   agent: Clone) -> None:
    """The default. The trunk holds the file; nobody asked this machine to run it."""
    _trunk_gets(lab, {FLOW_FILE: FLOW})
    agent.work("feat/backend", BACKEND)
    assert lab.states() == ["merged"]
    assert len(lab.runs()) == 1


def test_a_red_workflow_leaves_the_trunk_where_it_was(lab: Lab, agent: Clone) -> None:
    _with_the_workflow(lab, steps={"recording": 1})
    before = lab.dev()
    agent.work("feat/backend", BACKEND)
    (outcome,) = lab.drain()
    assert outcome.state == "red"
    assert outcome.detail == f"{FLOW_FILE}: recording: exit 1"
    assert lab.dev() == before
    result = lab.result("feat/backend")
    assert result["state"] == "red" and result["steps"] == {"lint": 0, "pytest": 0}
    assert result["path_workflows"][FLOW_FILE]["steps"] == {"recording": 1}


@pytest.mark.parametrize(("its_plan", "said"), [
    ({"steps": {}}, "its step recording did not run: a run that left it out is not a green"),
    ({"steps": {"other": 0}}, "its step recording did not run"),
    ({"exit": 3}, "the pipeline tool exited 3"),
    ({"steps": {"recording": None}}, "recording: started, and its end was not seen"),
    ({"outcomes": {"recording": "skipped: no network"}},
     "recording: ended early for want of a network, which no step of this workflow may do"),
])
def test_what_makes_a_workflow_s_run_red(lab: Lab, agent: Clone, its_plan: dict[str, Any],
                                         said: str) -> None:
    _with_the_workflow(lab, **its_plan)
    before = lab.dev()
    agent.work("feat/backend", BACKEND)
    (outcome,) = lab.drain()
    assert outcome.state == "red"
    assert f"{FLOW_FILE}: {said}" in outcome.detail
    assert lab.dev() == before


def test_a_red_main_run_starts_no_workflow(lab: Lab, agent: Clone) -> None:
    _with_the_workflow(lab)
    lab.plan(steps={"lint": 0, "pytest": 1},
             by_pipeline={"the recording workflow": {"steps": {"recording": 0}}})
    agent.work("feat/backend", BACKEND)
    (outcome,) = lab.drain()
    assert outcome.state == "red" and outcome.detail == "pytest: exit 1"
    assert len(lab.runs()) == 1


def test_a_workflow_the_settings_name_and_the_trunk_does_not_hold_is_a_red(
        lab: Lab, agent: Clone) -> None:
    """Nobody can say it was satisfied, so nothing is merged past it."""
    lab.set(path_workflows=[FLOW_FILE])
    before = lab.dev()
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "red"
    assert outcome.detail == f"{FLOW_FILE}: the settings name it and dev does not hold it"
    assert lab.dev() == before and len(lab.runs()) == 1


def test_a_workflow_file_the_reader_cannot_follow_is_a_red(lab: Lab, agent: Clone) -> None:
    _with_the_workflow(lab, FLOW.replace("    path:\n      - backend/**\n      - scripts/check-backend\n",
                                         "    path: [backend/**]\n"))
    before = lab.dev()
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "red"
    assert "its paths or its steps cannot be read (when: " in outcome.detail
    assert "whether this change starts it is not known" in outcome.detail
    assert lab.dev() == before and len(lab.runs()) == 1


def test_with_no_network_a_due_workflow_is_the_machine_s_failure(lab: Lab,
                                                               agent: Clone) -> None:
    """It downloads what it runs. The change was not judged, and no red is recorded."""
    _with_the_workflow(lab)
    lab.set(network_check=DOWN)
    before = lab.dev()
    agent.work("feat/backend", BACKEND)
    (outcome,) = lab.drain()
    assert outcome.state == "machine-failure"
    assert f"{FLOW_FILE} downloads what it runs and this machine has no network now" in outcome.detail
    assert "says nothing about the change" in outcome.detail
    assert lab.dev() == before and len(lab.runs()) == 1
    assert lab.result("feat/backend")["state"] == "machine-failure"
    # A change that starts no workflow is merged with no network, as before.
    lab.clone("agent-b").work("feat/x", CODE)
    assert lab.states() == ["merged"]


def test_once_its_toolchains_are_cached_a_workflow_runs_with_no_network(lab: Lab,
                                                                        agent: Clone) -> None:
    _with_the_workflow(lab)
    lab.set(network_check=DOWN, path_workflows_need_network=False)
    tip = agent.work("feat/backend", BACKEND)
    assert lab.states() == ["merged"]
    main, by_path = lab.runs()
    assert "HG_CI_NETWORK=none" in _envs(by_path)
    assert lab.dev() == tip


def test_a_machine_that_cannot_run_a_workflow_does_not_judge_the_change(lab: Lab,
                                                                        agent: Clone) -> None:
    _with_the_workflow(lab, exit=1, steps={}, machine_failure="docker is not running")
    before = lab.dev()
    agent.work("feat/backend", BACKEND)
    (outcome,) = lab.drain()
    assert outcome.state == "machine-failure"
    assert f"{FLOW_FILE}: docker is not running" in outcome.detail
    assert lab.dev() == before
    assert lab.result("feat/backend")["state"] == "machine-failure"


def test_the_first_workflow_that_is_not_green_stops_the_next(lab: Lab, agent: Clone) -> None:
    second = ".woodpecker/second.yml"
    _trunk_gets(lab, {
        FLOW_FILE: FLOW,
        second: FLOW.replace("recording", "second-check"),
    })
    lab.set(path_workflows=[FLOW_FILE, second])
    lab.plan(by_pipeline={"the recording workflow": {"steps": {"recording": 0}},
                          "the second-check workflow": {"steps": {"second-check": 0}}})
    tip = agent.work("feat/both", BACKEND)
    assert lab.states() == ["merged"]
    assert len(lab.runs()) == 3
    note = lab.note(tip)
    assert note is not None and sorted(note["path_workflows"]) == [FLOW_FILE, second]

    lab.plan(by_pipeline={"the recording workflow": {"steps": {"recording": 2}},
                          "the second-check workflow": {"steps": {"second-check": 0}}})
    lab.clone("agent-b").work("feat/again", {"backend/more.py": "1\n"})
    (outcome,) = lab.drain()
    assert outcome.state == "red" and outcome.detail == f"{FLOW_FILE}: recording: exit 2"
    assert len(lab.runs()) == 5, "the main run and the first workflow, and no third run"


def test_a_governed_change_that_starts_a_workflow_waits_with_both_runs_behind_it(
        lab: Lab, agent: Clone) -> None:
    _with_the_workflow(lab)
    tip = agent.work("feat/gov", {**GOVERNED, **BACKEND})
    (outcome,) = lab.drain()
    assert outcome.state == "awaiting-approval"
    assert len(lab.runs()) == 2
    assert lab.clone("owner").approve(tip).returncode == 0
    (seen,) = lab.drain()
    assert seen.state == "approval-seen" and seen.data["merged"] == ["feat/gov"]
    assert lab.dev() == tip
    assert len(lab.runs()) == 2, "merged on the runs it had"
    note = lab.note(tip)
    assert note is not None and note["path_workflows"][FLOW_FILE]["steps"] == {"recording": 0}
