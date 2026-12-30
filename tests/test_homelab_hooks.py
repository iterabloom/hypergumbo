# SPDX-License-Identifier: AGPL-3.0-or-later
"""The homelab repository's two hooks: the guard refuses, and the other only records.

The scripts are ``scripts/homelab/pre-receive`` and ``scripts/homelab/post-receive``;
their rules are in ``scripts/homelab/hglab/policy.py`` and ``hooks.py``. The tests push
with real ``git push`` to a throwaway bare repository that has the real scripts
installed as its hooks (``tests/_homelab_harness.py``), once for each kind of pusher.

What is pinned:

* **the guard permits by naming.** Each ref namespace has the pushers who may write it;
  a ref no rule names, a pusher the settings do not name, and a push with no pusher at
  all are refused. With no settings file the guard refuses everything: it never fails
  open. One refused ref refuses the whole push;
* **nobody pushes the trunk, a tag, a note, a worker job, the cache, or a branch's
  result**: those are the worker's and the sync job's, and they are how a green is
  told from a claim of one;
* **only the owner approves, and a claim is created once**;
* **the hook that runs after a push starts nothing.** It queues a pushed branch, records
  an approval with who pushed it and when, and notes the time of a work-in-progress ref.
  The trunk, the notes and every other ref are as the push left them.

The rule table itself (``policy.decide``) is also checked without git, for every
pusher against every namespace, so a gap in the pushed cases is not a gap in the rule.
"""
# covers: scripts/homelab/pre-receive
# covers: scripts/homelab/post-receive
# covers: scripts/homelab/hglab/policy.py
# covers: scripts/homelab/hglab/hooks.py
# covers: scripts/homelab/hglab/config.py
# covers: scripts/homelab/hglab/jobqueue.py
# covers: scripts/homelab/hglab/codeowners.py
# covers: scripts/homelab/hglab/pathglob.py
# covers: scripts/homelab/hglab/gitio.py
# covers: scripts/homelab/hglab/__init__.py

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import time
from pathlib import Path

import pytest
from _homelab_harness import HOMELAB, PUSHERS, REPO_ROOT, Lab, make_lab
from hglab import codeowners, gitio, hooks, jobqueue, pathglob, policy
from hglab import config as lab_config

ZERO = gitio.ZERO
A, B = "a" * 40, "b" * 40


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return make_lab(tmp_path, monkeypatch)


def _config() -> lab_config.Config:
    return lab_config.from_dict({"repo": "/r", "state_dir": "/s", "work_dir": "/w",
                                 "pushers": dict(PUSHERS)})


# ── the rule table, without git ─────────────────────────────────────────────

#: ref -> the kinds of pusher that may CREATE it. Everyone else is refused.
CREATE = {
    "refs/heads/feat/x": {"owner", "agent"},
    "refs/heads/dev": set(),
    "refs/heads/main": set(),
    "refs/heads/badges": set(),
    "refs/tags/v1": set(),
    "refs/notes/ci": set(),
    "refs/notes/commits": set(),
    "refs/jobs/worker/7": set(),
    "refs/cache/wheels": set(),
    "refs/results/heads/feat/x": set(),
    f"refs/approvals/{A}": {"owner"},
    f"refs/approvals/sync-waive/audit/{A}": {"owner"},
    f"refs/approvals/sync-dismiss/{A}": {"owner"},
    "refs/claims/worker/7/0": {"runner"},
    "refs/results/worker/7/0": {"runner"},
    "refs/sync/status": set(),
    "refs/sync/stranded/3": set(),
    "refs/github/dev": set(),
    "refs/anything/else": set(),
    "HEAD": set(),
    # A name that would stand where the worker or the sync job needs a directory.
    "refs/heads/main/x": set(),
    "refs/heads/HEAD": set(),
    "refs/heads/sync-requeue": set(),
    "refs/heads/sync-requeue/0123456789ab": set(),
    "refs/heads/sync-requeue-mine": {"owner", "agent"},
    "refs/heads/HEAD/x": set(),
    "refs/heads/feat/HEAD": {"owner", "agent"},
    "refs/results/heads": set(),
    "refs/notes": set(),
    "refs/tags": set(),
    "refs/jobs/worker": set(),
    # A claim or a result is a job's two names and a shard number, no more and no less.
    "refs/claims/worker": set(),
    "refs/claims/worker/7": set(),
    "refs/claims/worker/7/0/x": set(),
    "refs/results/worker/7": set(),
    "refs/results/worker/7/zero": set(),
    # A name git allows and a later reader may not survive.
    "refs/heads/caf\u00e9": set(),
    "refs/heads/a\u00a0b": set(),
    "refs/tags/\u00a0x": set(),
    "refs/heads/a b": set(),
    "refs/heads/a,b": set(),
    "refs/heads/-x": {"owner", "agent"},
    "refs/heads/feat/x.y_z+1@2=3": {"owner", "agent"},
}


@pytest.mark.parametrize("ref", sorted(CREATE))
@pytest.mark.parametrize("pusher", sorted(PUSHERS))
def test_who_may_create_which_ref(pusher: str, ref: str) -> None:
    allowed = PUSHERS[pusher] in CREATE[ref]
    why = policy.decide(_config(), pusher, ref, ZERO, A)
    assert (why == "") is allowed, why


@pytest.mark.parametrize("space", ["refs/scratch", "refs/jobs"])
def test_a_pushers_own_namespace_is_its_own(space: str) -> None:
    config = _config()
    assert policy.decide(config, "agent-a", f"{space}/agent-a/1", ZERO, A) == ""
    assert policy.decide(config, "owner", f"{space}/owner/1", ZERO, A) == ""
    assert "is this pusher's own" in policy.decide(config, "agent-b", f"{space}/agent-a/1",
                                                   ZERO, A)
    assert "is this pusher's own" in policy.decide(config, "owner", f"{space}/agent-a/1",
                                                   ZERO, A)
    # A name that only begins with the pusher's is another pusher's.
    assert policy.decide(config, "agent-a", f"{space}/agent-ab/1", ZERO, A) != ""
    assert "claims and results only" in policy.decide(config, "runner-1",
                                                      f"{space}/runner-1/1", ZERO, A)


def test_a_claim_is_created_once_and_never_moved() -> None:
    config = _config()
    ref = "refs/claims/worker/7/0"
    assert policy.decide(config, "runner-1", ref, ZERO, A) == ""
    assert "already exists" in policy.decide(config, "runner-2", ref, A, B)
    assert "already exists" in policy.decide(config, "runner-1", ref, A, B)
    assert "removed by the cleanup" in policy.decide(config, "runner-1", ref, A, ZERO)


def test_a_result_may_be_moved_by_a_runner_and_removed_by_nobody() -> None:
    config = _config()
    ref = "refs/results/worker/7/0"
    assert policy.decide(config, "runner-1", ref, A, B) == ""
    assert "removed by the cleanup" in policy.decide(config, "runner-1", ref, A, ZERO)


def test_what_may_be_deleted() -> None:
    config = _config()
    assert policy.decide(config, "agent-a", "refs/heads/feat/x", A, ZERO) == ""
    assert policy.decide(config, "agent-a", "refs/scratch/agent-a/x", A, ZERO) == ""
    assert policy.decide(config, "agent-a", "refs/jobs/agent-a/1", A, ZERO) == ""
    assert policy.decide(config, "agent-b", "refs/scratch/agent-a/x", A, ZERO) != ""
    assert policy.decide(config, "owner", "refs/heads/dev", A, ZERO) != ""
    assert "removed by the cleanup" in policy.decide(config, "owner", f"refs/approvals/{A}",
                                                     A, ZERO)


@pytest.mark.parametrize("pusher", ["", "stranger", "agent", "owner "])
def test_a_pusher_the_settings_do_not_name_is_refused_everything(pusher: str) -> None:
    why = policy.decide(_config(), pusher, "refs/heads/feat/x", ZERO, A)
    assert "is not known here" in why


# ── the guard, with real pushes ─────────────────────────────────────────────

def _refused(done: subprocess.CompletedProcess[str], text: str) -> None:
    assert done.returncode != 0
    assert text in done.stderr, done.stderr


def test_an_agent_and_the_owner_push_branches_and_a_runner_does_not(lab: Lab) -> None:
    for pusher in ("agent-a", "owner"):
        clone = lab.clone(pusher)
        tip = clone.commit({"x.txt": pusher})
        assert clone.push(f"HEAD:refs/heads/feat/{pusher}").returncode == 0
        assert lab.ref(f"refs/heads/feat/{pusher}") == tip
    runner = lab.clone("runner-1")
    runner.commit({"x.txt": "runner"})
    _refused(runner.push("HEAD:refs/heads/feat/runner"),
             "refused: refs/heads/feat/runner: a runner pushes claims and results")
    assert lab.ref("refs/heads/feat/runner") == ""


@pytest.mark.parametrize("pusher", ["owner", "agent-a", "runner-1"])
@pytest.mark.parametrize("branch", ["dev", "main", "badges"])
def test_nobody_pushes_a_protected_branch(lab: Lab, pusher: str, branch: str) -> None:
    before = lab.refs()
    clone = lab.clone(pusher)
    clone.commit({"x.txt": "moved"})
    _refused(clone.push(f"HEAD:refs/heads/{branch}"),
             f"refused: refs/heads/{branch}: {branch} is moved by the worker and the sync job")
    _refused(clone.push(f"HEAD:refs/heads/{branch}", force=True), f"refused: refs/heads/{branch}")
    assert lab.refs() == before


@pytest.mark.parametrize("pusher", ["owner", "agent-a", "runner-1"])
def test_nobody_pushes_a_tag_a_note_a_worker_job_the_cache_or_a_branchs_result(
        lab: Lab, pusher: str) -> None:
    before = lab.refs()
    clone = lab.clone(pusher)
    clone.git("tag", "v1")
    clone.git("notes", "--ref", "ci", "add", "-m", '{"verdict": "passed"}', "HEAD")
    _refused(clone.push("refs/tags/v1"), "tags are set by the sync job")
    _refused(clone.push("refs/notes/ci"), "notes are written by the worker")
    _refused(clone.push("HEAD:refs/jobs/worker/1"), "the worker's own jobs are written by")
    _refused(clone.push("HEAD:refs/cache/wheels"), "the package cache is published by")
    _refused(clone.push("HEAD:refs/results/heads/feat/x"), "a branch's result is written by")
    _refused(clone.push("HEAD:refs/elsewhere/x"), "no rule allows a push to this ref")
    assert lab.refs() == before


def test_only_the_owner_approves(lab: Lab) -> None:
    tip = lab.dev()
    for pusher in ("agent-a", "runner-1"):
        _refused(lab.clone(pusher).approve(tip), "only the owner approves")
    assert lab.ref(f"refs/approvals/{tip}") == ""
    owner = lab.clone("owner")
    assert owner.approve(tip).returncode == 0
    assert lab.ref(f"refs/approvals/{tip}") == tip
    _refused(owner.push(f":refs/approvals/{tip}"), "removed by the cleanup, not by a push")
    assert lab.ref(f"refs/approvals/{tip}") == tip


def test_scratch_and_job_refs_belong_to_their_pusher(lab: Lab) -> None:
    a, b = lab.clone("agent-a"), lab.clone("agent-b")
    for space in ("scratch", "jobs"):
        assert a.push(f"HEAD:refs/{space}/agent-a/1").returncode == 0
        _refused(b.push(f"HEAD:refs/{space}/agent-a/2"), "is this pusher's own")
        _refused(b.push(f":refs/{space}/agent-a/1"), "is this pusher's own")
        assert lab.ref(f"refs/{space}/agent-a/1") == lab.dev()
        assert a.push(f":refs/{space}/agent-a/1").returncode == 0
        assert lab.ref(f"refs/{space}/agent-a/1") == ""


def test_of_two_runners_claiming_one_shard_exactly_one_wins(lab: Lab) -> None:
    """Each runner pushes a claim of its own making. A claim both made identically would
    be one object, and the second push of it is nothing to git: it reports success with
    no update, and no hook runs. So a claim names its claimant."""
    first, second = lab.clone("runner-1"), lab.clone("runner-2")
    mine = first.commit(message="claimed by runner-1")
    theirs = second.commit(message="claimed by runner-2")
    assert first.push("HEAD:refs/claims/worker/1/0").returncode == 0
    assert second.push("HEAD:refs/claims/worker/1/0").returncode != 0
    _refused(second.push("HEAD:refs/claims/worker/1/0", force=True),
             "this claim already exists: another runner has it")
    assert lab.ref("refs/claims/worker/1/0") == mine != theirs
    _refused(lab.clone("agent-a").push("HEAD:refs/claims/worker/2/0"), "only a runner claims")


def test_a_runner_pushes_results_and_an_agent_does_not(lab: Lab) -> None:
    runner = lab.clone("runner-1")
    first = runner.commit({"result.json": "{}"})
    assert runner.push("HEAD:refs/results/worker/1/0").returncode == 0
    second = runner.commit({"result.json": '{"exit": 0}'})
    assert runner.push("HEAD:refs/results/worker/1/0").returncode == 0
    assert lab.ref("refs/results/worker/1/0") == second != first
    _refused(lab.clone("agent-a").push("HEAD:refs/results/worker/2/0"),
             "only a runner pushes a result")


def test_a_branch_is_deleted_by_whoever_may_push_it(lab: Lab) -> None:
    clone = lab.clone("agent-a")
    clone.work("feat/gone", {"x.txt": "x"})
    _refused(lab.clone("runner-1").push(":refs/heads/feat/gone"), "refused: refs/heads/feat/gone")
    assert clone.push(":refs/heads/feat/gone").returncode == 0
    assert lab.ref("refs/heads/feat/gone") == ""
    _refused(clone.push(":refs/heads/dev"), "refused: refs/heads/dev")


def test_one_refused_ref_refuses_the_whole_push(lab: Lab) -> None:
    before = lab.refs()
    clone = lab.clone("agent-a")
    clone.commit({"x.txt": "x"})
    done = clone.push("HEAD:refs/heads/feat/fine", "HEAD:refs/heads/dev")
    _refused(done, "refused: refs/heads/dev")
    assert "refused: refs/heads/feat/fine" not in done.stderr
    assert "Nothing in this push was applied." in done.stderr
    assert lab.refs() == before
    assert lab.queue() == []


def test_a_push_with_no_pusher_or_an_unknown_one_is_refused(lab: Lab) -> None:
    clone = lab.clone("agent-a")
    clone.commit({"x.txt": "x"})
    _refused(clone.push("HEAD:refs/heads/feat/x", pusher=None), "'<none>' is not known here")
    _refused(clone.push("HEAD:refs/heads/feat/x", pusher="stranger"),
             "'stranger' is not known here")
    assert lab.ref("refs/heads/feat/x") == ""


def test_with_no_settings_the_guard_refuses(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    clone = lab.clone("owner")
    clone.commit({"x.txt": "x"})
    monkeypatch.setenv("HG_HOMELAB_CONFIG", str(lab.tmp / "no-such-file.json"))
    _refused(clone.push("HEAD:refs/heads/feat/x"), "refused: cannot read the settings")
    lab.config_file.write_text("[]")
    monkeypatch.setenv("HG_HOMELAB_CONFIG", str(lab.config_file))
    _refused(clone.push("HEAD:refs/heads/feat/x"), "not a JSON object")
    assert lab.ref("refs/heads/feat/x") == ""


def test_the_scripts_are_executable_and_need_nothing_installed() -> None:
    import ast
    import sys

    for name in ("pre-receive", "post-receive", "worker", "cleanup", "run-exec", "hg-approve",
                 "runner", "publish-cache"):
        script = HOMELAB / name
        assert script.stat().st_mode & stat.S_IXUSR, name
        assert script.read_text().startswith("#!/usr/bin/env python3\n"), name
    for module in sorted((HOMELAB / "hglab").glob("*.py")):
        tree = ast.parse(module.read_text(encoding="utf-8"))
        top = {alias.name.split(".")[0] for node in ast.walk(tree)
               if isinstance(node, ast.Import) for alias in node.names}
        top |= {node.module.split(".")[0] for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.module and node.level == 0}
        assert top <= set(sys.stdlib_module_names), (module.name, top)


# ── the hook that runs after a push ─────────────────────────────────────────

def test_a_pushed_branch_is_queued_and_nothing_else_happens(lab: Lab) -> None:
    before = lab.refs()
    clone = lab.clone("agent-a")
    tip = clone.work("feat/x", {"src/app.py": "print('changed')\n"})
    (entry,) = lab.queue()
    assert {k: entry[k] for k in ("kind", "branch", "tip", "pusher")} == {
        "kind": "branch", "branch": "feat/x", "tip": tip, "pusher": "agent-a"}
    assert lab.refs() == {**before, "refs/heads/feat/x": tip}
    assert lab.runs() == [] and lab.gate_calls() == []
    assert not lab.work.exists()
    assert lab.log() == []


def test_each_push_of_a_branch_is_queued_in_the_order_it_came(lab: Lab) -> None:
    clone = lab.clone("agent-a")
    first = clone.work("feat/x", {"x.txt": "1"})
    second = clone.commit({"x.txt": "2"})
    assert clone.push("HEAD:refs/heads/feat/x").returncode == 0
    other = lab.clone("agent-b").work("feat/y", {"y.txt": "1"})
    assert [(e["branch"], e["tip"]) for e in lab.queue()] == [
        ("feat/x", first), ("feat/x", second), ("feat/y", other)]


def test_a_deleted_branch_is_not_queued(lab: Lab) -> None:
    clone = lab.clone("agent-a")
    clone.work("feat/x", {"x.txt": "1"})
    assert clone.push(":refs/heads/feat/x").returncode == 0
    assert [e["branch"] for e in lab.queue()] == ["feat/x"]


def test_an_approval_is_recorded_with_who_pushed_it_and_when(lab: Lab) -> None:
    tip = lab.dev()
    start = time.time()
    assert lab.clone("owner").approve(tip).returncode == 0
    (record,) = lab.approvals()
    assert record["ref"] == f"refs/approvals/{tip}"
    assert record["commit"] == tip and record["pusher"] == "owner"
    assert start - 1 <= record["at"] <= time.time() + 1
    assert record["identity"] == "" and record["trunk_at"] == tip, "dev itself changes nothing"
    (entry,) = lab.queue()
    assert entry["kind"] == "approval" and entry["ref"] == f"refs/approvals/{tip}"


def test_an_approval_is_recorded_with_the_change_it_is_of_at_that_moment(lab: Lab) -> None:
    """The record is of the change as the trunk stood when the owner approved, with the
    trunk's commit beside it. (Why it is not worked out again later: the worker's test of
    a commit stacked on an unmerged fix.)"""
    before = lab.dev()
    tip = lab.clone("agent-a").work("feat/gov", {"GOVERNED.md": "new rules\n"})
    wanted = gitio.change_identity(lab.bare, "refs/heads/dev", tip)
    assert lab.clone("owner").approve(tip).returncode == 0
    (record,) = lab.approvals()
    assert len(wanted) == 64
    assert record["identity"] == wanted and record["trunk_at"] == before
    waiver = f"refs/approvals/sync-waive/audit/{tip}"
    owner = lab.clone("owner")
    owner.git("fetch", "--quiet", "origin")
    assert owner.push(f"{tip}:{waiver}").returncode == 0
    assert lab.approvals()[-1]["identity"] == "", "a waiver is not an approval of a change"


def test_the_push_is_told_what_its_approval_is_of(lab: Lab) -> None:
    """The owner may have read the change before the trunk moved. What the approval
    records is the change as it stands at the push, and the push says which files."""
    tip = lab.clone("agent-a").work("feat/gov", {"GOVERNED.md": "new rules\n", "a b.txt": "x\n"})
    done = lab.clone("owner").approve(tip)
    assert done.returncode == 0
    assert f"approval recorded: {tip[:12]} as a change to 2 file(s) against dev at " in done.stderr
    assert "GOVERNED.md, a b.txt" in done.stderr
    (record,) = lab.approvals()
    assert record["files"] == ["GOVERNED.md", "a b.txt"] and record["why_not"] == ""


def test_the_push_is_told_when_its_approval_counts_for_nothing(lab: Lab) -> None:
    owner = lab.clone("owner")
    done = owner.approve(lab.dev())
    assert done.returncode == 0
    assert "APPROVAL NOT COUNTED" in done.stderr and "changes nothing against dev" in done.stderr
    owner.git("checkout", "--quiet", "--orphan", "island")
    island = owner.commit({"GOVERNED.md": "new rules\n"}, "no history in common")
    done = owner.push(f"{island}:refs/approvals/{island}")
    assert "APPROVAL NOT COUNTED" in done.stderr and "no history in common with dev" in done.stderr


def test_a_refused_approval_leaves_no_record(lab: Lab) -> None:
    assert lab.clone("agent-a").approve(lab.dev()).returncode != 0
    assert lab.approvals() == [] and lab.queue() == []


def test_work_in_progress_refs_are_timed_and_not_queued(lab: Lab) -> None:
    agent, runner = lab.clone("agent-a"), lab.clone("runner-1")
    assert agent.push("HEAD:refs/scratch/agent-a/wip", "HEAD:refs/jobs/agent-a/1").returncode == 0
    runner.commit(message="claim")
    assert runner.push("HEAD:refs/claims/agent-a/1/0",
                       "HEAD:refs/results/agent-a/1/0").returncode == 0
    times = json.loads(hooks.ref_times_file(lab.state).read_text())
    assert sorted(times) == ["refs/claims/agent-a/1/0", "refs/jobs/agent-a/1",
                             "refs/results/agent-a/1/0", "refs/scratch/agent-a/wip"]
    assert all(abs(at - time.time()) < 60 for at in times.values())
    assert lab.queue() == []


def test_a_line_is_two_object_names_and_a_ref_and_anything_else_is_kept_apart() -> None:
    """A line that is not read is REPORTED, never dropped: the guard refuses the push
    for it. Splitting at any white space and passing over what did not come to three
    words would leave a ref with a no-break space in its name judged by nobody."""
    nbsp = f"{A} {B} refs/tags/\u00a0x\n".encode()
    lines = [f"{A} {B} refs/heads/x\n".encode(), b"\n", b"two words\n", nbsp,
             f"{A} {B} refs/heads/b".encode() + b"\xff\n", f"{A}  {B} refs/heads/y\n".encode(),
             f"{A} nothex refs/heads/z\n".encode(), f"{A} {B} refs/heads/w extra\n".encode()]
    read, unread = hooks.updates(lines)
    assert read == [(A, B, "refs/heads/x")]
    assert len(unread) == 6
    assert hooks.updates(io.StringIO(f"{A} {B} refs/heads/x\n")) == ([(A, B, "refs/heads/x")], [])
    wide = "c" * 64
    assert hooks.updates([f"{wide} {wide} refs/heads/x\n"])[0] == [(wide, wide, "refs/heads/x")]


@pytest.mark.parametrize("pusher", ["agent-a", "runner-1", "owner", None])
@pytest.mark.parametrize("ref", [
    "refs/tags/\u00a0x", "refs/notes/ci/\u00a0x", "refs/cache/\u00a0x",
    "refs/results/heads/\u00a0x", "refs/jobs/worker/1/\u00a0x", "refs/heads/main/\u00a0x",
    "refs/approvals/" + "a" * 40 + "/\u00a0x", "refs/heads/caf\u00e9",
])
def test_a_ref_name_git_allows_and_a_reader_might_not_is_refused_to_everyone(
        lab: Lab, pusher: str | None, ref: str) -> None:
    before = lab.refs()
    clone = lab.clone("agent-a")
    done = clone.push(f"HEAD:{ref}", pusher=pusher)
    assert done.returncode != 0
    assert "refused:" in done.stderr and "Nothing in this push was applied." in done.stderr
    assert lab.refs() == before
    assert lab.queue() == []


def test_no_ref_may_stand_where_the_worker_needs_a_directory(lab: Lab) -> None:
    runner, agent = lab.clone("runner-1"), lab.clone("agent-a")
    runner.commit(message="a claim")
    _refused(runner.push("HEAD:refs/results/heads"), "a branch's result is written by the worker")
    _refused(runner.push("HEAD:refs/claims/worker"), "a claim is refs/claims/<job>/<number>/")
    _refused(runner.push("HEAD:refs/results/worker/1"), "a result is refs/results/<job>/")
    agent.commit({"x.txt": "x"})
    _refused(agent.push("HEAD:refs/heads/main/x"), "no branch may stand under its name")
    _refused(agent.push("HEAD:refs/heads/dev/x"), "refused: refs/heads/dev/x")


def test_a_branch_under_the_name_head_is_refused_because_it_stops_every_clone(
        lab: Lab) -> None:
    """A clone keeps the remote's HEAD as ``refs/remotes/origin/HEAD``; beside a branch
    ``HEAD/x`` that name cannot be made, and the clone fails. The worker clones for every
    run and every question to the gate."""
    agent = lab.clone("agent-a")
    agent.commit({"x.txt": "x"})
    _refused(agent.push("HEAD:refs/heads/HEAD/x"), "stops this repository being cloned")
    _refused(agent.push("HEAD:refs/heads/HEAD"), "stops this repository being cloned")
    assert lab.clone("agent-b").sha() == lab.dev()
    # What the refusal is for, shown on a repository with no guard:
    bare = lab.tmp / "unguarded.git"
    subprocess.run(["git", "clone", "--quiet", "--bare", str(lab.bare), str(bare)], check=True)
    gitio.git(bare, "update-ref", "refs/heads/HEAD/x", lab.dev())
    done = subprocess.run(["git", "clone", "--quiet", str(bare), str(lab.tmp / "broken")],
                          capture_output=True, text=True, check=False)
    assert done.returncode != 0


def test_the_hooks_are_not_run_for_the_workers_own_writes(lab: Lab) -> None:
    """``git update-ref`` and a fetch into the repository run no receive hook, which is
    how the worker and the sync job write what no pusher may."""
    tip = lab.clone("agent-a").work("feat/x", {"x.txt": "1"})
    queued = len(lab.queue())
    gitio.git(lab.bare, "update-ref", "refs/heads/dev", tip)
    assert lab.dev() == tip
    assert len(lab.queue()) == queued


# ── the queue ───────────────────────────────────────────────────────────────

def test_the_queue_gives_entries_back_in_order_and_whole(tmp_path: Path) -> None:
    for number in range(5):
        jobqueue.enqueue(tmp_path, {"kind": "branch", "n": number})
    (jobqueue.queue_dir(tmp_path) / ".half-written.json.tmp").write_text("{")
    (jobqueue.queue_dir(tmp_path) / "notes.txt").write_text("not an entry")
    entries = [jobqueue.read(path) for path in jobqueue.pending(tmp_path)]
    assert [entry["n"] for entry in entries] == [0, 1, 2, 3, 4]
    assert all("queued_at" in entry for entry in entries)
    assert jobqueue.pending(tmp_path / "nothing-here") == []
    assert jobqueue.read_records(tmp_path / "no-records.jsonl") == []


# ── the settings ────────────────────────────────────────────────────────────

def test_settings_that_cannot_be_read_as_meant_are_refused() -> None:
    good = {"repo": "/r", "state_dir": "/s", "work_dir": "/w", "pushers": {"owner": "owner"}}
    config = lab_config.from_dict({**good, "protected": ["dev"], "claim_wait_seconds": 5})
    assert config.protected == ("dev",) and config.repo == Path("/r")
    assert config.owners == frozenset({"owner"})
    assert config.role_of("owner") == "owner" and config.role_of("nobody") == ""
    for change, said in [
            ({"colour": "blue"}, "unknown setting: colour"),
            ({"pushers": {"x": "admin"}}, "role 'admin' is not one of"),
            ({"pushers": {"caf\u00e9": "agent"}}, "cannot name a ref namespace"),
            ({"pushers": {"a b": "agent"}}, "cannot name a ref namespace"),
            ({"pushers": {"worker": "agent"}}, "cannot name a ref namespace"),
            ({"pushers": {"heads": "runner"}}, "cannot name a ref namespace"),
            ({"pushers": {"a/b": "agent"}}, "cannot name a ref namespace"),
            ({"pushers": {"": "agent"}}, "cannot name a ref namespace"),
            ({"pushers": ["owner"]}, "missing setting: pushers")]:
        with pytest.raises(lab_config.ConfigError, match=said):
            lab_config.from_dict({**good, **change})
    for missing in ("repo", "state_dir", "work_dir", "pushers"):
        with pytest.raises(lab_config.ConfigError, match=f"missing setting: {missing}"):
            lab_config.from_dict({k: v for k, v in good.items() if k != missing})


def test_the_settings_file_is_named_by_one_variable(tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"repo": "/r", "state_dir": "/s", "work_dir": "/w",
                                "pushers": {}}))
    monkeypatch.setenv("HG_HOMELAB_CONFIG", str(path))
    assert lab_config.load().repo == Path("/r")
    monkeypatch.delenv("HG_HOMELAB_CONFIG")
    assert lab_config.DEFAULT_PATH.startswith("/etc/")
    if not os.path.exists(lab_config.DEFAULT_PATH):
        with pytest.raises(lab_config.ConfigError, match="cannot read the settings"):
            lab_config.load()


# ── which files the owner approves ──────────────────────────────────────────

def test_the_last_matching_line_decides_and_a_line_with_no_owner_frees() -> None:
    text = ("# who approves what\n"
            "/AGENTS.md  @owner\n"
            "/.agent/    @owner\n"
            "/.agent/tracker/.ops/\n"
            "/scripts/auto-pr @owner   # the merge script\n"
            "*.key @owner\n"
            "docs/**/secret.md @owner\n")
    changed = ["AGENTS.md", "docs/AGENTS.md", ".agent/hooks/x.sh", ".agent/tracker/.ops/a.ops",
               "scripts/auto-pr", "scripts/auto-pr-extra", "deep/down/id.key",
               "docs/a/b/secret.md", "docs/secret.md", "src/app.py"]
    assert codeowners.governed(changed, text) == [
        "AGENTS.md", ".agent/hooks/x.sh", "scripts/auto-pr", "deep/down/id.key",
        "docs/a/b/secret.md", "docs/secret.md"]
    assert codeowners.governed(changed, "") == []


def test_a_line_that_cannot_be_read_asks_the_owner_for_everything() -> None:
    assert codeowners.governed(["src/app.py"], "[a-z]*.py @owner\n") == ["src/app.py"]
    assert codeowners.governed(["src/app.py"], "/ @owner\n") == ["src/app.py"]
    # ...whatever a later line says: one that frees the path does not free it.
    assert codeowners.governed(["src/app.py", "docs/x.md"],
                               "[a-z]*.py @owner\n/src/\n/docs/\n") == ["src/app.py", "docs/x.md"]


def test_with_no_codeowners_at_all_the_owner_is_asked_for_everything() -> None:
    assert codeowners.governed(["src/app.py", "README.md"], None) == ["src/app.py", "README.md"]
    assert codeowners.governed(["src/app.py"], "") == []


def test_codeowners_itself_is_always_the_owners_whatever_it_says() -> None:
    assert codeowners.governed(["CODEOWNERS", "a.py"], "/a.py @owner\n/CODEOWNERS\n") == [
        "CODEOWNERS", "a.py"]
    assert codeowners.governed(["CODEOWNERS"], "") == ["CODEOWNERS"]
    assert codeowners.governed(["docs/CODEOWNERS"], "") == []


def test_a_path_with_a_newline_in_it_does_not_fall_between_the_patterns() -> None:
    assert codeowners.governed(["gov/a\nb", "gov/x\ny/z"], "/gov/ @owner\n") == [
        "gov/a\nb", "gov/x\ny/z"]
    assert codeowners.governed(["a\n.key"], "*.key @owner\n") == ["a\n.key"]


def test_this_repositorys_own_codeowners_is_read_as_github_reads_it() -> None:
    text = (REPO_ROOT / "CODEOWNERS").read_text(encoding="utf-8")
    assert all(pattern is not None for pattern, _owned in codeowners.rules(text))
    changed = ["AGENTS.md", "CODEOWNERS", ".githooks/pre-push", ".agent/hooks/x.py",
               "scripts/auto-pr", ".woodpecker/woodpecker.yml",
               ".agent/tracker/.ops/.WI-x.ops", ".agent/tracker-workspace/.ops/.WI-x.ops",
               "packages/hypergumbo-core/src/hypergumbo_core/ir.py", "scripts/smart-test",
               "docs/AGENTS.md", "CHANGELOG.md"]
    assert codeowners.governed(changed, text) == [
        "AGENTS.md", "CODEOWNERS", ".githooks/pre-push", ".agent/hooks/x.py",
        "scripts/auto-pr", ".woodpecker/woodpecker.yml"]


@pytest.mark.parametrize(("pattern", "path", "expected"), [
    ("**/*.py", "a.py", True),
    ("**/*.py", "a/b/c.py", True),
    ("**/*.py", "a/b/c.pyc", False),
    ("scripts/**", "scripts/a/b", True),
    ("scripts/**", "scripts", False),
    ("scripts/**", "other/scripts/a", False),
    (".woodpecker.yml", ".woodpecker.yml", True),
    (".woodpecker.yml", "xwoodpecker.yml", False),
    ("*.toml", "a/b.toml", False),
    ("a?c", "abc", True),
    ("a?c", "a/c", False),
    ("gov/**", "gov/a\nb", True),
    ("**/*.py", "a\nb.py", True),
    ("**/*.py", "a.py\n", False),
])
def test_path_patterns(pattern: str, path: str, expected: bool) -> None:
    assert pathglob.matches(pattern, path) is expected


# ── git readings ────────────────────────────────────────────────────────────

def _identity(lab: Lab, tip: str) -> str:
    return gitio.change_identity(lab.bare, "refs/heads/dev", tip)


def _move_dev(lab: Lab, files: dict[str, str | None]) -> None:
    other = lab.clone("agent-b").work("feat/moves-dev", files)
    gitio.git(lab.bare, "update-ref", "refs/heads/dev", other)


def test_a_changes_identity_survives_a_rebase_over_commits_to_other_files(lab: Lab) -> None:
    a = lab.clone("agent-a")
    first = a.work("feat/x", {"x.txt": "one\n"})
    assert _identity(lab, lab.dev()) == ""
    wanted = _identity(lab, first)
    assert len(wanted) == 64
    _move_dev(lab, {"y.txt": "other\n"})
    a.git("fetch", "--quiet", "origin")
    a.git("rebase", "--quiet", "origin/dev")
    assert a.push("HEAD:refs/heads/feat/x", force=True).returncode == 0
    rebased = a.sha()
    assert rebased != first
    assert _identity(lab, rebased) == wanted
    assert _identity(lab, first) == wanted, "the old tip, judged against the trunk as it is now"
    a.commit({"x.txt": "two\n"})
    assert a.push("HEAD:refs/heads/feat/x").returncode == 0
    assert _identity(lab, a.sha()) != wanted


def _two_versions(lab: Lab, first: str, second: str, name: str = "src/app.py",
                  seed: str | None = None) -> tuple[str, str]:
    """The identities of two branches that each change one file, to ``first`` and to
    ``second``; with ``seed``, the trunk's file is that text beforehand."""
    if seed is not None:
        _move_dev(lab, {name: seed})
    one = lab.clone("agent-a").work("feat/one", {name: first})
    two = lab.clone("agent-a").work("feat/two", {name: second})
    return _identity(lab, one), _identity(lab, two)


def test_a_changes_identity_tells_apart_what_a_patch_id_does_not(lab: Lab) -> None:
    """``git patch-id`` ignores white space and where in a file a hunk lands. In Python
    the first is the difference between a line inside a block and after it."""
    inside, after = _two_versions(lab, "if a:\n    b()\n    c()\n", "if a:\n    b()\nc()\n")
    assert inside and after and inside != after


def test_the_same_edit_at_another_place_is_another_change(lab: Lab) -> None:
    filler = "# ----\n" * 8
    seed = "    return 1\n" + filler + "    return 1\n"
    first, second = _two_versions(lab, "    return 2\n" + filler + "    return 1\n",
                                  "    return 1\n" + filler + "    return 2\n", seed=seed)
    assert first and second and first != second


def test_a_change_of_mode_is_a_change(lab: Lab) -> None:
    a = lab.clone("agent-a")
    plain = a.work("feat/plain", {"tool.sh": "#!/bin/sh\n"})
    a.start("feat/exec")
    (a.path / "tool.sh").write_text("#!/bin/sh\n")
    a.git("add", "tool.sh")
    a.git("update-index", "--chmod=+x", "tool.sh")
    a.git("commit", "--quiet", "-m", "executable")
    assert a.push("HEAD:refs/heads/feat/exec").returncode == 0
    assert _identity(lab, plain) != _identity(lab, a.sha())


def test_a_rebase_over_a_change_to_the_same_file_is_another_change(lab: Lab) -> None:
    a = lab.clone("agent-a")
    first = a.work("feat/x", {"notes.txt": "a\nb\nc\n", "other.txt": "1\n"})
    wanted = _identity(lab, first)
    _move_dev(lab, {"other.txt": "0\n"})
    assert _identity(lab, first) == wanted, "an unmerged tip keeps its own fork point"
    again = lab.clone("agent-a").work("feat/again", {"notes.txt": "a\nb\nc\n",
                                                     "other.txt": "1\n"})
    assert _identity(lab, again) != wanted, "other.txt now goes from 0 to 1, not from nothing"


def test_a_rename_lists_the_name_the_file_had_as_well(lab: Lab) -> None:
    a = lab.clone("agent-a")
    a.start("feat/rename")
    a.git("mv", "CODEOWNERS", "docs.txt")
    a.git("mv", ".woodpecker/woodpecker.yml", "pipeline.txt")
    a.git("mv", "src/app.py", "app.txt")
    tip = a.commit(message="three renames")
    assert a.push("HEAD:refs/heads/feat/rename").returncode == 0
    assert gitio.changed_files(lab.bare, "refs/heads/dev", tip) == [
        ".woodpecker/woodpecker.yml", "CODEOWNERS", "app.txt", "docs.txt", "pipeline.txt",
        "src/app.py"]


def test_a_name_that_is_not_ascii_is_listed_as_it_is(lab: Lab) -> None:
    tip = lab.clone("agent-a").work("feat/names", {
        "gov/\u00e9.md": "x\n", "src/\u00e9.py": "x\n", "a b.txt": "x\n", 'q"uote.txt': "x\n"})
    assert gitio.changed_files(lab.bare, "refs/heads/dev", tip) == sorted([
        "gov/\u00e9.md", "src/\u00e9.py", "a b.txt", 'q"uote.txt'])
    assert len(_identity(lab, tip)) == 64


def test_content_that_is_not_text_does_not_stop_a_reading(lab: Lab) -> None:
    a = lab.clone("agent-a")
    a.start("feat/bytes")
    (a.path / "latin1.txt").write_bytes(b"caf\xe9\n")
    (a.path / "blob.bin").write_bytes(bytes(range(256)))
    tip = a.commit(message="bytes")
    assert a.push("HEAD:refs/heads/feat/bytes").returncode == 0
    assert gitio.changed_files(lab.bare, "refs/heads/dev", tip) == ["blob.bin", "latin1.txt"]
    assert len(_identity(lab, tip)) == 64
    with pytest.raises(gitio.GitError, match="git rev-parse"):
        gitio.git(lab.bare, "rev-parse", "--verify", "refs/heads/none")


def test_a_bad_line_in_a_record_file_does_not_stop_its_readers(tmp_path: Path) -> None:
    path = tmp_path / "records.jsonl"
    jobqueue.append_record(path, {"n": 1})
    with path.open("a") as handle:
        handle.write('{"n": 2, "cut sho\n[1, 2]\n"text"\n\n')
    jobqueue.append_record(path, {"n": 3})
    assert jobqueue.read_records(path) == [{"n": 1}, {"n": 3}]
