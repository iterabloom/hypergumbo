# SPDX-License-Identifier: AGPL-3.0-or-later
"""The homelab repository's daily cleanup: old work-in-progress refs go, history stays.

The script is ``scripts/homelab/cleanup`` (``hglab/cleanup.py``). The tests run it against
a throwaway bare repository that the real hooks and the real worker have written to
(``tests/_homelab_harness.py``), with the clock moved forward by passing ``now``.

What is pinned:

* a scratch, job, claim or result ref is removed once it is older than the settings say,
  by the time it was last pushed or written, and not before;
* a ref with no recorded time is given one when first seen, so it is never removed on
  sight;
* an approval is removed once its change is in the trunk, and after thirty days whether
  or not it was used; a waiver is kept its thirty days even though its commit is in the
  trunk;
* branches, the trunk, tags and notes are never removed, and the repository is whole
  after being packed.
"""
# covers: scripts/homelab/cleanup
# covers: scripts/homelab/hglab/cleanup.py

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
from _homelab_harness import HOMELAB, Lab, make_lab
from hglab import cleanup, gitio

DAY = cleanup.DAY


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return make_lab(tmp_path, monkeypatch)


def _clean(lab: Lab, days: float, *, pack: bool = False) -> list[str]:
    return cleanup.run(lab.config(), now=time.time() + days * DAY, pack=pack)


def test_work_in_progress_refs_go_after_a_week_and_not_before(lab: Lab) -> None:
    agent, runner = lab.clone("agent-a"), lab.clone("runner-1")
    assert agent.push("HEAD:refs/scratch/agent-a/wip", "HEAD:refs/jobs/agent-a/1").returncode == 0
    runner.commit(message="a claim")
    assert runner.push("HEAD:refs/claims/agent-a/1/0",
                       "HEAD:refs/results/agent-a/1/0").returncode == 0
    mine = ["refs/claims/agent-a/1/0", "refs/jobs/agent-a/1", "refs/results/agent-a/1/0",
            "refs/scratch/agent-a/wip"]
    assert _clean(lab, 6) == []
    assert all(lab.ref(ref) for ref in mine)
    assert _clean(lab, 8) == mine
    assert not any(lab.ref(ref) for ref in mine)
    assert _clean(lab, 9) == []


def test_a_branchs_result_goes_at_the_same_age_and_history_stays(lab: Lab) -> None:
    agent = lab.clone("agent-a")
    lab.plan(by_branch={"feat/red": {"steps": {"lint": 0, "pytest": 1}, "exit": 1}})
    red = agent.work("feat/red", {"red.py": "1\n"})
    green = lab.clone("agent-b").work("feat/green", {"green.py": "1\n"})
    assert lab.states() == ["red", "merged"]
    before = lab.refs()
    assert {"refs/results/heads/feat/red", "refs/results/heads/feat/green"} <= set(before)

    assert _clean(lab, 8) == ["refs/results/heads/feat/green", "refs/results/heads/feat/red"]
    after = lab.refs()
    assert after == {ref: sha for ref, sha in before.items()
                     if not ref.startswith("refs/results/")}
    assert after["refs/heads/dev"] == green and after["refs/heads/feat/red"] == red
    assert lab.note(green) is not None


def test_a_ref_with_no_recorded_time_is_timed_from_when_it_is_first_seen(lab: Lab) -> None:
    gitio.git(lab.bare, "update-ref", "refs/scratch/agent-a/unrecorded", lab.dev())
    assert cleanup.run(lab.config(), now=time.time() + 100 * DAY, pack=False) == []
    assert lab.ref("refs/scratch/agent-a/unrecorded")
    assert cleanup.run(lab.config(), now=time.time() + 106 * DAY, pack=False) == []
    assert cleanup.run(lab.config(), now=time.time() + 108 * DAY, pack=False) == [
        "refs/scratch/agent-a/unrecorded"]


def test_an_approval_goes_once_its_change_is_in_the_trunk(lab: Lab) -> None:
    agent, owner = lab.clone("agent-a"), lab.clone("owner")
    tip = agent.work("feat/gov", {"GOVERNED.md": "new rules\n"})
    assert lab.states() == ["awaiting-approval"]
    assert owner.approve(tip).returncode == 0
    assert _clean(lab, 1) == [], "approved and not yet merged: it is still needed"
    assert lab.ref(f"refs/approvals/{tip}") == tip
    assert lab.states() == ["approval-seen"]
    assert lab.dev() == tip
    assert lab.ref(f"refs/approvals/{tip}") == "", "the merge removed the approval it spent"
    assert _clean(lab, 1) == []


def test_an_approval_nothing_spent_goes_once_its_commit_is_in_the_trunk(lab: Lab) -> None:
    """A change that needed no approval merges without spending the one it was given."""
    agent, owner = lab.clone("agent-a"), lab.clone("owner")
    tip = agent.work("feat/plain", {"plain.py": "1\n"})
    assert owner.approve(tip).returncode == 0
    assert _clean(lab, 1) == []
    assert lab.states() == ["merged", "approval-seen"]
    assert lab.ref(f"refs/approvals/{tip}") == tip
    assert _clean(lab, 1) == [f"refs/approvals/{tip}"]


def test_an_approval_ref_with_no_record_goes_but_never_on_sight(lab: Lab) -> None:
    """The cleanup runs beside the hooks. An approval whose ref has landed and whose
    record is a moment behind has, for that moment, no record: removed then, the owner's
    push would have succeeded and done nothing."""
    tip = lab.clone("agent-a").work("feat/gov", {"GOVERNED.md": "new rules\n"})
    gitio.git(lab.bare, "update-ref", f"refs/approvals/{tip}", tip)
    start = time.time()
    assert cleanup.run(lab.config(), now=start, pack=False) == []
    assert cleanup.run(lab.config(), now=start + cleanup.GRACE - 60, pack=False) == []
    assert lab.ref(f"refs/approvals/{tip}") == tip
    assert cleanup.run(lab.config(), now=start + cleanup.GRACE + 60, pack=False) == [
        f"refs/approvals/{tip}"]


def test_an_approval_just_pushed_is_left_alone_even_if_it_counts_for_nothing(
        lab: Lab) -> None:
    owner = lab.clone("owner")
    tip = lab.dev()
    assert owner.approve(tip).returncode == 0, "of a commit already in dev: it covers nothing"
    assert cleanup.run(lab.config(), now=time.time() + 60, pack=False) == []
    assert _clean(lab, 1) == [f"refs/approvals/{tip}"]


def test_an_approval_waited_on_through_a_rebase_is_kept_until_it_is_spent(lab: Lab) -> None:
    agent, owner = lab.clone("agent-a"), lab.clone("owner")
    approved = agent.work("feat/gov", {"GOVERNED.md": "new rules\n"})
    lab.clone("agent-b").work("feat/other", {"other.py": "1\n"})
    assert lab.states() == ["awaiting-approval", "merged"]
    assert owner.approve(approved).returncode == 0
    assert lab.states() == ["approval-seen"]
    agent.git("fetch", "--quiet", "origin")
    agent.git("rebase", "--quiet", "origin/dev")
    assert agent.push("HEAD:refs/heads/feat/gov", force=True).returncode == 0
    assert _clean(lab, 1) == []
    assert lab.ref(f"refs/approvals/{approved}") == approved
    assert lab.states() == ["merged"]
    assert lab.ref(f"refs/approvals/{approved}") == ""


def test_an_unused_approval_goes_after_thirty_days(lab: Lab) -> None:
    agent, owner = lab.clone("agent-a"), lab.clone("owner")
    lab.plan(steps={"lint": 0, "pytest": 1}, exit=1)
    tip = agent.work("feat/gov", {"GOVERNED.md": "new rules\n", "src/app.py": "broken\n"})
    assert owner.approve(tip).returncode == 0
    assert lab.states() == ["red", "approval-seen"]
    assert _clean(lab, 29) == ["refs/results/heads/feat/gov"]
    assert lab.ref(f"refs/approvals/{tip}") == tip
    assert _clean(lab, 31) == [f"refs/approvals/{tip}"]


def test_a_waiver_is_kept_its_thirty_days_though_its_commit_is_in_the_trunk(lab: Lab) -> None:
    owner = lab.clone("owner")
    tip = lab.dev()
    waiver = f"refs/approvals/sync-waive/audit/{tip}"
    owner.git("fetch", "--quiet", "origin")
    assert owner.push(f"{tip}:{waiver}").returncode == 0
    assert _clean(lab, 29) == []
    assert lab.ref(waiver) == tip
    assert _clean(lab, 31) == [waiver]


def test_a_dismissal_is_kept_until_the_sync_job_has_had_time_to_read_it(lab: Lab) -> None:
    """It approves no change, so by the approvals' rule it would go an hour after it
    was pushed; a sync job that was not running then would never see it."""
    owner = lab.clone("owner")
    tip = lab.dev()
    word = f"refs/approvals/sync-dismiss/{tip}"
    owner.git("fetch", "--quiet", "origin")
    assert owner.push(f"{tip}:{word}").returncode == 0
    assert _clean(lab, 29) == []
    assert lab.ref(word) == tip
    assert _clean(lab, 31) == [word]


def test_old_run_directories_go_and_recent_ones_stay(lab: Lab) -> None:
    lab.clone("agent-a").work("feat/x", {"x.py": "1\n"})
    assert lab.states() == ["merged"]
    (run,) = sorted(lab.work.glob("run-*"))
    assert (run / "log.txt").is_file()
    _clean(lab, 6)
    assert run.is_dir()
    _clean(lab, 8)
    assert not run.exists()


def test_the_repository_is_whole_after_being_packed(lab: Lab) -> None:
    tip = lab.clone("agent-a").work("feat/x", {"x.py": "1\n"})
    assert lab.states() == ["merged"]
    assert _clean(lab, 8, pack=True) == ["refs/results/heads/feat/x"]
    assert lab.dev() == tip and lab.note(tip) is not None
    done = subprocess.run(["git", "-C", str(lab.bare), "fsck", "--no-dangling"],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def test_the_cleanup_script_says_what_it_removed(lab: Lab) -> None:
    assert lab.clone("agent-a").push("HEAD:refs/scratch/agent-a/wip").returncode == 0
    done = subprocess.run([str(HOMELAB / "cleanup")], capture_output=True, text=True,
                          check=False, env=dict(os.environ), timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "cleanup: 0 ref(s) removed"
    assert lab.ref("refs/scratch/agent-a/wip")
