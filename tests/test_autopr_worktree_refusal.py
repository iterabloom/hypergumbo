# SPDX-License-Identifier: AGPL-3.0-or-later
"""auto-pr refuses to run from a linked worktree, before it writes anything.

Every file auto-pr keeps -- ``.git/PR_PENDING``, the detached watcher's
handle and log, ``AUTOPR_LAST_RESULT.json``, the history ledger, the vPR
queue -- is spelled ``$REPO_ROOT/.git/<name>``, with ``REPO_ROOT`` from
``git rev-parse --show-toplevel``. In a linked worktree ``.git`` is a FILE
pointing at the real git dir, so every one of those writes fails, and the
PR_PENDING gate other runs rely on is never set. The rule "auto-pr only from
the main checkout" lived in an agent's notes; this makes it the script's.

The refusal comes first, before the mode gate and before any state file:
the result sentinel cannot be written from a worktree either, so the only
record is the message and the exit code.
"""
# covers: scripts/auto-pr
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from test_autopr_result_sentinel import _init_fake_repo

REPO_ROOT = Path(__file__).resolve().parent.parent
AUTO_PR = REPO_ROOT / "scripts" / "auto-pr"


def _run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "FORGEJO_USER": "u", "FORGEJO_TOKEN": "t"}
    for key in ("AUTOPR_RESULT_FILE", "AUTOPR_HISTORY_FILE", "AUTO_PR_SIMULATE_OUTAGE"):
        env.pop(key, None)
    return subprocess.run(["bash", str(AUTO_PR), *args], cwd=str(cwd), env=env,
                          capture_output=True, text=True, timeout=120)


def _worktree(tmp_path: Path) -> tuple[Path, Path]:
    main = _init_fake_repo(tmp_path, branch="dev")
    wt = tmp_path / "wt"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "feature", str(wt)],
                   cwd=str(main), check=True, capture_output=True)
    assert (wt / ".git").is_file()  # reach: this IS a linked worktree
    return main, wt


def test_a_linked_worktree_is_refused_before_any_write(tmp_path: Path) -> None:
    main, wt = _worktree(tmp_path)
    proc = _run(wt, "--detach")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 1, out
    assert "worktree" in out and str(main) in out, out
    assert "Pushing" not in out and "Created PR" not in out, out
    git_dir = main / ".git"
    for name in ("PR_PENDING", "AUTOPR_WATCH.json", "AUTOPR_LAST_RESULT.json",
                 "autopr-detached.log"):
        assert not (git_dir / name).exists(), name


def test_wait_is_refused_in_a_worktree_too(tmp_path: Path) -> None:
    """The subcommands read the same .git paths."""
    _, wt = _worktree(tmp_path)
    proc = _run(wt, "wait", "1")
    assert proc.returncode == 1
    assert "worktree" in proc.stdout + proc.stderr


def test_the_main_checkout_is_not_refused(tmp_path: Path) -> None:
    """Non-vacuity control: the same repository's main checkout gets past the
    check (to the protected-branch refusal, which touches no network)."""
    main, _ = _worktree(tmp_path)
    proc = _run(main, "--foreground")
    out = proc.stdout + proc.stderr
    assert "worktree" not in out, out
    assert (main / ".git" / "AUTOPR_LAST_RESULT.json").exists()
