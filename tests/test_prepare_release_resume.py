# SPDX-License-Identifier: AGPL-3.0-or-later
"""``prepare-release VERSION --resume`` continues at the release checks.

Why the flag exists
-------------------
``prepare-release`` makes the release commit on ``release/vVERSION`` (steps
1-4), runs ``release-check`` (step 5), merges the commit into dev (step 6) and
opens the pull request from dev to main (step 7). When step 5 fails, the fix
belongs in the release commit, and the script says to amend it. Without a way
to continue, the operator ran steps 5, 6 and 7 by hand, and step 7 is a call
to the forge that only this script is meant to make. Starting again from dev
does not help where the failing check can only pass in the release commit: a
test that goes red the moment core's version changes, until a line that names
the new version follows it.

What is checked
---------------
The two guard blocks are lifted from the script between their markers and run
in a throwaway git repository, so the conditions are the script's own and not
a copy:

* ``resume checks``: the branch is ``release/vVERSION``, its last commit is
  the release commit (the subject step 4 writes, ``--tracker`` included), and
  that commit states the version in core's ``pyproject.toml``. The version is
  read from the commit, so an edit left in the working tree cannot stand in
  for it.
* ``resume base check``: the release commit sits on top of ``origin/dev``.

The rest is read from the script's text: steps 2, 3 and 4 lie inside the
block ``--resume`` skips, steps 5, 6 and 7 after it; the pull of dev is not
made on a resume; and the message of a failed step 5 names the flag.
"""
# covers: scripts/prepare-release

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PREPARE_RELEASE = REPO_ROOT / "scripts" / "prepare-release"

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    "PATH": "/usr/local/bin:/usr/bin:/bin",
}


def _script() -> str:
    return PREPARE_RELEASE.read_text(encoding="utf-8")


def _block(name: str) -> str:
    text = _script()
    start, end = f"# >>> {name}", f"# <<< {name}"
    assert text.count(start) == 1 and text.count(end) == 1, name
    return text[text.index(start):text.index(end)]


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, env=_GIT_ENV,
                          capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _repo(tmp_path: Path, *, version: str = "9.9.9", subject: str = "chore: release 9.9.9",
          branch: str = "release/v9.9.9") -> Path:
    """A repository on *branch* whose last commit is *subject* and states
    *version* for core, one commit ahead of ``origin/dev``."""
    repo = tmp_path / "repo"
    manifest = repo / "packages" / "hypergumbo-core" / "pyproject.toml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('[project]\nname = "hypergumbo-core"\nversion = "9.9.8"\n',
                        encoding="utf-8")
    _git(repo, "init", "-q", "-b", "dev")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "before the release")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    _git(repo, "checkout", "-q", "-b", branch)
    manifest.write_text(f'[project]\nname = "hypergumbo-core"\nversion = "{version}"\n',
                        encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", subject)
    return repo


def _run(repo: Path, body: str, *, resume: bool = True, version: str = "9.9.9",
         tracker: str = "") -> subprocess.CompletedProcess:
    message = f"chore: release {version}" + (f" (tracker {tracker})" if tracker else "")
    harness = "\n".join([
        "set -euo pipefail",
        "RED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''",
        f"RESUME={'true' if resume else 'false'}",
        "RESUME_AT='checks'",
        f"VERSION='{version}'",
        f"RELEASE_BRANCH='release/v{version}'",
        f"COMMIT_MSG='{message}'",
        "CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD)",
        body,
        "exit 0",
    ])
    return subprocess.run(["bash", "-c", harness], cwd=repo, env=_GIT_ENV,
                          capture_output=True, text=True)


# --- the release commit is there ------------------------------------------


def test_resume_accepts_the_release_commit_on_the_release_branch(tmp_path: Path) -> None:
    done = _run(_repo(tmp_path), _block("resume checks"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Resuming on release/v9.9.9 at the release commit" in done.stdout


def test_resume_accepts_an_amended_release_commit(tmp_path: Path) -> None:
    """The case the flag is for: the fix is amended in, the subject stays."""
    repo = _repo(tmp_path)
    (repo / "fix.txt").write_text("the fix\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--amend", "--no-edit")
    done = _run(repo, _block("resume checks"))
    assert done.returncode == 0, done.stdout + done.stderr


def test_resume_refuses_another_branch(tmp_path: Path) -> None:
    done = _run(_repo(tmp_path, branch="some/other"), _block("resume checks"))
    assert done.returncode == 1
    assert "--resume continues on 'release/v9.9.9'" in done.stdout
    assert "currently on 'some/other'" in done.stdout


def test_resume_refuses_a_fix_left_as_its_own_commit(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "fix.txt").write_text("the fix\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "fix: what the checks found")
    done = _run(repo, _block("resume checks"))
    assert done.returncode == 1
    assert "the last commit is not the release commit" in done.stdout
    assert "found:    fix: what the checks found" in done.stdout


def test_resume_wants_the_tracker_version_of_the_first_run(tmp_path: Path) -> None:
    repo = _repo(tmp_path, subject="chore: release 9.9.9 (tracker 0.5.0)")
    assert _run(repo, _block("resume checks")).returncode == 1
    assert _run(repo, _block("resume checks"), tracker="0.5.0").returncode == 0


def test_resume_refuses_a_release_commit_at_another_version(tmp_path: Path) -> None:
    done = _run(_repo(tmp_path, version="9.9.7"), _block("resume checks"))
    assert done.returncode == 1
    assert "states version '9.9.7', not '9.9.9'" in done.stdout


def test_the_version_is_read_from_the_commit_not_the_working_tree(tmp_path: Path) -> None:
    repo = _repo(tmp_path, version="9.9.7")
    (repo / "packages" / "hypergumbo-core" / "pyproject.toml").write_text(
        '[project]\nname = "hypergumbo-core"\nversion = "9.9.9"\n', encoding="utf-8")
    assert _run(repo, _block("resume checks")).returncode == 1


def test_without_the_flag_the_block_does_nothing(tmp_path: Path) -> None:
    done = _run(_repo(tmp_path, branch="some/other"), _block("resume checks"), resume=False)
    assert done.returncode == 0 and done.stdout == ""


# --- it sits on top of dev -------------------------------------------------


def test_resume_accepts_a_release_commit_on_top_of_dev(tmp_path: Path) -> None:
    done = _run(_repo(tmp_path), _block("resume base check"))
    assert done.returncode == 0 and done.stdout == ""


def test_resume_refuses_when_dev_moved_on(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "dev")
    (repo / "later.txt").write_text("merged meanwhile\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "merged meanwhile")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    _git(repo, "checkout", "-q", "release/v9.9.9")
    done = _run(repo, _block("resume base check"))
    assert done.returncode == 1
    assert "dev has commits the release branch lacks" in done.stdout
    assert "git rebase origin/dev" in done.stdout
    assert _run(repo, _block("resume base check"), resume=False).returncode == 0


# --- what the flag skips, read from the text -------------------------------


def test_steps_two_to_four_are_skipped_and_five_to_seven_are_not() -> None:
    text = _script()
    skipped = _block("steps 2-4")
    for step in ("Step 2: Bump version", "Step 3: Update CHANGELOGs", "Step 4: Commit changes"):
        assert step in skipped, step
    assert "bump-version" in skipped and 'git commit -s -m "$COMMIT_MSG"' in skipped
    after = text[text.index("# <<< steps 2-4"):]
    for step in ("Step 5: Run release checks", "Step 6: Push release commit to dev",
                 "Step 7: Create PR to main"):
        assert step in after and step not in skipped, step
    # The block is the `else` arm of the flag's test, closed right after it.
    before = text[:text.index("# >>> steps 2-4")].rstrip().splitlines()
    assert before[-1] == "else"
    assert "if $RESUME; then" in before[-4:]
    assert after.splitlines()[1] == "fi"


def test_nothing_after_the_skipped_steps_reads_a_variable_only_they_set() -> None:
    """The script runs under ``set -u``. The first resume ever made (12.0.0)
    did all its work and then died on its last lines, which read
    ``TRACKER_PYPROJECT``, set in step 2."""
    text = _script()
    skipped = _block("steps 2-4")
    before = text[:text.index("# >>> steps 2-4")]
    after = text[text.index("# <<< steps 2-4"):]
    assigned = re.compile(r"^\s*([A-Z][A-Z0-9_]*)=", re.M)
    only_there = set(assigned.findall(skipped)) - set(assigned.findall(before))
    read_later = sorted(name for name in only_there
                        if re.search(r"\$\{?" + name + r"\b", after))
    assert not read_later, f"set only in the steps --resume skips, read after them: {read_later}"
    assert "TRACKER_PYPROJECT" in set(assigned.findall(before))  # the check can see it


def test_dev_is_not_pulled_into_the_release_branch_on_a_resume() -> None:
    """It is pulled on a first run, and on a resume that continues on dev itself (at
    the wait for GitHub: tests/test_release_gate.py), never on the release branch."""
    lines = _script().splitlines()
    pull = next(i for i, line in enumerate(lines) if line.strip() == "run git pull origin dev")
    assert lines[pull - 1].strip() == 'if ! $RESUME || [[ "$RESUME_AT" == "publish" ]]; then'
    assert lines[pull + 1].strip() == "fi"


def test_the_dev_branch_check_is_for_a_first_run_only() -> None:
    text = _script()
    guard = text.index("if ! $RESUME; then", text.index("# <<< resume checks"))
    assert text.index("Must be on 'dev' branch") > guard
    assert text.index("Must be on 'dev' branch") < text.index("Flushing pending tracker ops")


def test_a_failed_check_names_the_way_to_continue() -> None:
    text = _script()
    failed = text[text.index("Release checks failed"):text.index("Step 6: Push release commit")]
    assert "git commit --amend" in failed and "--resume" in failed
    assert "${TRACKER_VERSION:+ --tracker $TRACKER_VERSION}" in failed


def test_the_flag_is_parsed_and_documented() -> None:
    text = _script()
    assert "        --resume)\n            RESUME=true\n" in text
    assert text.count("[--resume]") == 2  # both usage lines
    header = text[:text.index("set -euo pipefail")]
    assert "--resume" in header


def test_the_script_parses() -> None:
    done = subprocess.run(["bash", "-n", str(PREPARE_RELEASE)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
