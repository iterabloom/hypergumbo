# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hg-approve <branch>``: the owner sees the governed diff, answers, and the ref is pushed.

The command is ``scripts/homelab/hg-approve`` (``hglab/approve.py``). It is run here in
the owner's clone of a throwaway homelab repository with the real hooks and the real
worker (``tests/_homelab_harness.py``), with the answer typed for it.

What is pinned:

* what is shown is the change as the branch and the trunk stand at that moment, with the
  files that need the owner marked and their diff, and only theirs unless asked;
* only ``y`` or ``yes`` approves, and only at a terminal; anything else pushes nothing;
* a branch that changes nothing governed is never asked about;
* nothing is pushed if the trunk or the branch moved while the diff was being read;
* when the worker's report for the tip lists other files than are shown, that is said,
  and when the remote then does not count the approval the command fails;
* the clone is left as it was: no branch moved, no ref of the command's left behind.
"""
# covers: scripts/homelab/hg-approve
# covers: scripts/homelab/hglab/approve.py

from __future__ import annotations

import io
import subprocess
from pathlib import Path
from typing import Any

import pytest
from _homelab_harness import HOMELAB, Clone, Lab, make_lab
from hglab import approve, gitio

GOVERNED = {"GOVERNED.md": "new rules\n"}


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    made = make_lab(tmp_path, monkeypatch)
    monkeypatch.setenv("HG_PUSHER", "owner")     # as the SSH server would for the owner's key
    return made


@pytest.fixture
def owner(lab: Lab) -> Clone:
    return lab.clone("owner")


class Said:
    """What one run of the command printed, and how it ended."""

    def __init__(self, code: int, out: str, err: str) -> None:
        self.code, self.out, self.err = code, out, err


def _run(owner: Clone, *argv: str, answer: Any = "y\n", interactive: bool = True) -> Said:
    out, err = io.StringIO(), io.StringIO()
    stdin = io.StringIO(answer) if isinstance(answer, str) else answer
    code = approve.main([*argv, "--remote", "origin"], cwd=owner.path, stdin=stdin, out=out,
                        err=err, interactive=interactive)
    return Said(code, out.getvalue(), err.getvalue())


def _held(lab: Lab, files: dict[str, str | None], branch: str = "feat/gov") -> str:
    tip = lab.clone("agent-a").work(branch, files)
    assert lab.states() == ["awaiting-approval"]
    return tip


def test_the_owner_sees_the_governed_diff_answers_yes_and_the_branch_merges(
        lab: Lab, owner: Clone) -> None:
    tip = _held(lab, {**GOVERNED, "src/app.py": "print('changed')\n"})
    before = owner.sha()
    said = _run(owner, "feat/gov")
    assert said.code == 0, said.err
    assert f"feat/gov is at {tip[:12]}; dev is at {lab.dev()[:12]}" in said.out
    assert "The worker's last word on feat/gov, for this tip: awaiting-approval" in said.out
    assert "It changes 2 file(s); the 1 marked * need your approval:" in said.out
    assert "  * GOVERNED.md\n" in said.out and "    src/app.py\n" in said.out
    assert "-the rules\n+new rules\n" in said.out
    assert "print('changed')" not in said.out, "only the governed files' diff, unless asked"
    assert "1 other file(s) are changed and not shown" in said.out
    assert f"Approve {tip[:12]} of feat/gov, for the 1 file(s) marked *? [y/N]" in said.err
    assert "approval recorded" in said.err and "Approved." in said.err
    assert lab.ref(f"refs/approvals/{tip}") == tip
    assert lab.states() == ["approval-seen"]
    assert lab.dev() == tip
    assert owner.sha() == before, "the clone's own branch did not move"
    assert gitio.refs_under(owner.path, "refs/hg-approve/") == {}


@pytest.mark.parametrize("answer", ["n\n", "\n", "", "maybe\n", "yy\n", " no \n"])
def test_anything_but_yes_pushes_nothing(lab: Lab, owner: Clone, answer: str) -> None:
    tip = _held(lab, GOVERNED)
    said = _run(owner, "feat/gov", answer=answer)
    assert said.code == 1
    assert "Not approved: nothing was pushed." in said.err
    assert lab.ref(f"refs/approvals/{tip}") == "" and lab.approvals() == []


@pytest.mark.parametrize("answer", ["y\n", "Y\n", "yes\n", " YES \n"])
def test_y_or_yes_approves(lab: Lab, owner: Clone, answer: str) -> None:
    tip = _held(lab, GOVERNED)
    assert _run(owner, "feat/gov", answer=answer).code == 0
    assert lab.ref(f"refs/approvals/{tip}") == tip


def test_an_approval_is_given_at_a_terminal_or_not_at_all(lab: Lab, owner: Clone) -> None:
    tip = _held(lab, GOVERNED)
    said = _run(owner, "feat/gov", answer="y\n", interactive=False)
    assert said.code == 2
    assert "given by a person at a terminal: nothing was pushed" in said.err
    assert "+new rules" in said.out, "the diff is still shown"
    assert lab.ref(f"refs/approvals/{tip}") == ""


def test_a_branch_that_changes_nothing_governed_is_not_asked_about(lab: Lab,
                                                                  owner: Clone) -> None:
    tip = lab.clone("agent-a").work("feat/plain", {"src/app.py": "print(1)\n"})

    class Unread(io.StringIO):
        def readline(self, *args: Any) -> str:
            raise AssertionError("nothing governed: no question should be asked")

    said = _run(owner, "feat/plain", answer=Unread())
    assert said.code == 0
    assert "None of the 1 file(s) it changes needs your approval." in said.out
    assert lab.ref(f"refs/approvals/{tip}") == ""


def test_the_whole_diff_is_shown_when_asked_for(lab: Lab, owner: Clone) -> None:
    _held(lab, {**GOVERNED, "src/app.py": "print('changed')\n"})
    said = _run(owner, "feat/gov", "--all", answer="n\n")
    assert "+new rules" in said.out and "+print('changed')" in said.out
    assert "other file(s) are changed and not shown" not in said.out


def test_a_file_named_like_a_pattern_is_shown_as_itself(lab: Lab, owner: Clone) -> None:
    """Read as a pattern, the name would match a file that is NOT governed and not
    match the file itself."""
    _held(lab, {"gov/[a-z]*.md": "odd name\n", "gov/free/abc.md": "not governed\n",
                "gov/x y.md": "a space\n"})
    said = _run(owner, "feat/gov", answer="n\n")
    assert "  * gov/[a-z]*.md\n" in said.out and "  * gov/x y.md\n" in said.out
    assert "    gov/free/abc.md\n" in said.out
    assert said.out.count("+odd name") == 1 and said.out.count("+a space") == 1
    assert "+not governed" not in said.out


def test_nothing_is_pushed_if_the_trunk_moved_while_the_diff_was_read(lab: Lab,
                                                                    owner: Clone) -> None:
    tip = _held(lab, GOVERNED)
    other = lab.clone("agent-b").work("feat/other", {"other.py": "1\n"})

    class WhileReading(io.StringIO):
        def readline(self, *args: Any) -> str:
            assert lab.states() == ["merged"]       # the other branch merges meanwhile
            return "y\n"

    said = _run(owner, "feat/gov", answer=WhileReading())
    assert lab.dev() == other
    assert said.code == 1
    assert "moved on origin while you were reading" in said.err
    assert "Nothing was pushed; run it again." in said.err
    assert lab.ref(f"refs/approvals/{tip}") == ""


def test_nothing_is_pushed_if_the_branch_moved_while_the_diff_was_read(lab: Lab,
                                                                     owner: Clone) -> None:
    agent = lab.clone("agent-a")
    tip = agent.work("feat/gov", GOVERNED)

    class WhileReading(io.StringIO):
        def readline(self, *args: Any) -> str:
            agent.commit({"GOVERNED.md": "new rules\nand one the owner did not see\n"})
            assert agent.push("HEAD:refs/heads/feat/gov", pusher="agent-a").returncode == 0
            return "y\n"

    said = _run(owner, "feat/gov", answer=WhileReading())
    assert said.code == 1 and "moved on origin while you were reading" in said.err
    assert gitio.refs_under(lab.bare, "refs/approvals/") == {}
    assert lab.ref(f"refs/approvals/{tip}") == ""


def test_a_report_the_trunk_has_moved_under_is_called_out_and_the_approval_fails(
        lab: Lab, owner: Clone) -> None:
    """A fix is held; a commit stacked on it undoes the fix and adds a file, and is
    reported as needing one file. The fix merges. Shown now, the stacked commit changes
    two governed files; the remote does not count an approval of it, and the command
    says so and fails."""
    a = lab.clone("agent-a")
    fix = a.work("feat/fix", {"GOVERNED.md": "the rules, fixed\n"})
    a.git("checkout", "--quiet", "-B", "feat/stacked")
    stacked = a.commit({"GOVERNED.md": "the rules\n", "gov/g.md": "g\n"})
    assert a.push("HEAD:refs/heads/feat/stacked", pusher="agent-a").returncode == 0
    assert lab.states() == ["awaiting-approval", "awaiting-approval"]
    assert _run(owner, "feat/fix").code == 0
    lab.drain()
    assert lab.dev() == fix

    said = _run(owner, "feat/stacked")
    assert "NOTE: the worker reported 1 file(s) needing approval (gov/g.md), and 2 need it now" in said.out
    assert "  * GOVERNED.md\n" in said.out and "  * gov/g.md\n" in said.out
    assert "-the rules, fixed\n+the rules\n" in said.out, "the revert is in front of the owner"
    assert said.code == 1
    assert "APPROVAL NOT COUNTED" in said.err
    assert "take it as NOT approved" in said.err and "Approved." not in said.err
    lab.drain()
    assert lab.dev() == fix and stacked != fix


def test_a_commit_that_already_has_an_approval_ref_is_not_asked_about_again(
        lab: Lab, owner: Clone) -> None:
    lab.plan(steps={"lint": 0, "pytest": 1}, exit=1)
    tip = lab.clone("agent-a").work("feat/gov", GOVERNED)
    assert lab.states() == ["red"]
    assert _run(owner, "feat/gov").code == 0
    again = _run(owner, "feat/gov", answer="y\n")
    assert again.code == 1
    assert f"{tip[:12]} already has an approval ref on origin" in again.out
    assert "[y/N]" not in again.err
    assert len(lab.approvals()) == 1


def test_a_branch_already_in_the_trunk_has_nothing_to_approve(lab: Lab, owner: Clone) -> None:
    lab.clone("agent-a").work("feat/plain", {"plain.py": "1\n"})
    assert lab.states() == ["merged"]
    said = _run(owner, "feat/plain")
    assert said.code == 0 and "dev already contains it" in said.out


def test_a_branch_that_does_not_contain_the_trunk_is_said_to_need_a_rebase(
        lab: Lab, owner: Clone) -> None:
    late = lab.clone("agent-a")
    late.start("feat/gov")
    late.commit(GOVERNED)
    lab.clone("agent-b").work("feat/other", {"other.py": "1\n"})
    assert lab.states() == ["merged"]
    assert late.push("HEAD:refs/heads/feat/gov", pusher="agent-a").returncode == 0
    said = _run(owner, "feat/gov", answer="n\n")
    assert "NOTE: the branch does not contain dev as it is now" in said.out
    assert "other.py" not in said.out, "what dev gained is not part of the branch's change"


@pytest.mark.parametrize(("argv", "wanted"), [
    (["no-such-branch"], "could not be fetched from origin"),
    (["bad name"], "is not a branch name the homelab repository takes"),
    (["caf\u00e9"], "is not a branch name the homelab repository takes"),
])
def test_a_branch_that_cannot_be_looked_at_ends_with_the_reason(lab: Lab, owner: Clone,
                                                              argv: list[str],
                                                              wanted: str) -> None:
    said = _run(owner, *argv)
    assert said.code == 2 and wanted in said.err
    assert gitio.refs_under(owner.path, "refs/hg-approve/") == {}


def test_the_remote_is_named_by_a_flag_or_a_variable(lab: Lab, owner: Clone,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    tip = _held(lab, GOVERNED)
    out, err = io.StringIO(), io.StringIO()
    code = approve.main(["feat/gov"], cwd=owner.path, stdin=io.StringIO("y\n"), out=out,
                        err=err, interactive=True)
    assert code == 2
    assert "this clone has no remote named 'homelab' (it has: origin)" in err.getvalue()
    monkeypatch.setenv("HG_HOMELAB_REMOTE", "origin")
    assert approve.main(["feat/gov"], cwd=owner.path, stdin=io.StringIO("y\n"),
                        out=io.StringIO(), err=io.StringIO(), interactive=True) == 0
    assert lab.ref(f"refs/approvals/{tip}") == tip


def test_someone_who_is_not_the_owner_is_refused_by_the_guard(
        lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    tip = _held(lab, GOVERNED)
    monkeypatch.setenv("HG_PUSHER", "agent-a")
    said = _run(lab.clone("agent-a"), "feat/gov")
    assert said.code == 1
    assert "only the owner approves" in said.err and "nothing was approved" in said.err
    assert lab.ref(f"refs/approvals/{tip}") == ""


def test_outside_a_clone_it_says_where_to_run_it(tmp_path: Path) -> None:
    err = io.StringIO()
    assert approve.main(["feat/x"], cwd=tmp_path, stdin=io.StringIO(""), out=io.StringIO(),
                        err=err, interactive=True) == 2
    assert "inside a clone" in err.getvalue()


def test_the_command_is_a_script_that_explains_itself() -> None:
    done = subprocess.run([str(HOMELAB / "hg-approve"), "--help"], capture_output=True,
                          text=True, check=False, timeout=60)
    assert done.returncode == 0
    assert "usage: hg-approve" in done.stdout and "--remote" in done.stdout


def test_run_as_a_script_with_no_terminal_it_pushes_nothing(lab: Lab, owner: Clone) -> None:
    tip = _held(lab, GOVERNED)
    done = subprocess.run([str(HOMELAB / "hg-approve"), "feat/gov", "--remote", "origin"],
                          cwd=owner.path, input="y\n", capture_output=True, text=True,
                          check=False, timeout=120)
    assert done.returncode == 2
    assert "+new rules" in done.stdout
    assert "given by a person at a terminal" in done.stderr
    assert lab.ref(f"refs/approvals/{tip}") == ""
