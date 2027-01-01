# SPDX-License-Identifier: MPL-2.0
"""Git hook entry point: put back pending ops a git command dropped.

``htrac git-hook reference-transaction <state>`` (ref lines on stdin) and
``htrac git-hook post-checkout <prev> <new> <flag>`` are what a repository's
``reference-transaction`` and ``post-checkout`` hooks run: the shims
``htrac setup`` installs when ``setup.install_recovery_hooks`` is true, and
hypergumbo's own ``.githooks``. Each decides whether the git command it rides
on can have dropped pending ``.ops`` files and, if so, union-restores them from
the out-of-repo journal (:func:`journal.recover`, over the roots ``htrac
recover`` reads). The rules live here, once, so that no hook script carries a
copy of them.

Why two hooks. Pending ops sit in untracked or modified working-tree files
until auto-sync commits them, so a command that rewrites the working tree drops
them. ``git reset --hard`` rewrites the tree and THEN updates the ref, so a
``reference-transaction`` hook in the ``committed`` state runs after the loss
and can repair it. ``git checkout <branch>`` moves HEAD as a symbolic ref, which
no reference transaction reports, so ``post-checkout`` covers it. No hook fires
for ``git clean`` or ``git stash``; ``htrac reconcile`` is the answer there.

When it does nothing, and why:

* **reference-transaction, any state but ``committed``.** ``prepared`` comes
  before the working tree changed (nothing lost yet) and ``aborted`` changed
  nothing.
* **post-checkout with flag 0.** A file checkout (``git checkout -- path``)
  does not switch branches; restoring there would undo the file the user just
  asked for.
* **While the recovery-suppression lock is HELD** (``.git/tracker-recover-disabled``,
  :class:`journal.RecoverSuppressionLock`). ``htrac sync`` and hypergumbo's
  ``auto-pr`` hold it for their whole run. Their own ``git merge --ff-only``
  fires the hook just before its overwrite check, and a restore at that moment
  would put a journalled-but-uncommitted op back as an UNTRACKED file, which
  aborts the very fast-forward that was committing it. The test is the lock,
  not the file: the OS drops an flock when its holder dies, so a file left by a
  killed run is inert. :func:`journal.recover_suppression_status` peeks with a
  fresh ``open``, which conflicts with the holder's lock even though a hook is
  the holder's descendant and inherits its fd.
* **``GIT_REFLOG_ACTION`` starting ``merge``, ``pull`` or ``rebase``.** These
  bring ops rather than drop them, and the same untracked-file restore would
  abort them midway. ``reset`` and ``checkout`` set no such action.
* **Every ref on stdin under ``refs/remotes/``.** That is a fetch, which never
  touches the working tree. No ref lines at all (stdin empty or consumed by an
  earlier hook) does not count as a fetch, and the hook restores.
* **The working directory is not the top of a working tree.** git runs a hook
  at the top of the working tree (in the git directory of a bare repository),
  so a ``.git`` next to the working directory is required; an enclosing
  repository is never searched for, which would restore another repository's
  ops.

* **The sync target already holds the ops** the working tree lacks. The branch
  is older than their merge; nothing was dropped (:mod:`journal`, "Only what is
  pending comes back").

What it never does. It runs no git command that writes, so it cannot re-fire the
hook that called it; the one it runs reads the sync target, and only when ops are
missing. It prints nothing (the journal-root lookup's remarks about an unloadable config go
nowhere) and it returns 0 whatever happens: a hook's failure can fail the git
command that ran it (``post-checkout``'s status becomes ``git checkout``'s),
and a recovery aid must not be able to do that.
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TextIO

#: The hooks this module answers, in the order setup installs them.
HOOK_NAMES = ("reference-transaction", "post-checkout")

#: ``GIT_REFLOG_ACTION`` prefixes of the operations that bring ops in.
_CONSTRUCTIVE_ACTIONS = ("merge", "pull", "rebase")


def _is_fetch(ref_lines: Iterable[str]) -> bool:
    """True iff at least one ref was named and every one is remote-tracking."""
    refs = [parts[2] for parts in (line.split() for line in ref_lines) if len(parts) >= 3]
    return bool(refs) and all(ref.startswith("refs/remotes/") for ref in refs)


def _suppressed(git_dir: Path) -> bool:
    """True iff a live process holds the recovery-suppression lock."""
    from .journal import recover_suppression_status

    return recover_suppression_status(git_dir).held


def _recover(repo_root: Path) -> None:
    """Restore ``repo_root``'s journalled ops from every root ``recover`` reads."""
    from . import journal
    from .cli import _journal_roots

    for root in _journal_roots(repo_root, None, "git-hook"):
        journal.recover(repo_root, root)


def _dispatch(argv: Sequence[str], stdin: TextIO) -> None:
    """Decide and, when the command can have dropped ops, restore them."""
    if not argv or argv[0] not in HOOK_NAMES:
        return
    name, args = argv[0], argv[1:]
    if name == "reference-transaction" and args[:1] != ["committed"]:
        return
    if name == "post-checkout" and args[2:3] != ["1"]:
        return
    repo_root = Path.cwd()
    git_dir = repo_root / ".git"
    if not git_dir.exists() or _suppressed(git_dir):
        return
    if name == "reference-transaction":
        if os.environ.get("GIT_REFLOG_ACTION", "").startswith(_CONSTRUCTIVE_ACTIONS):
            return
        if _is_fetch(stdin.read().splitlines()):
            return
    _recover(repo_root)


def run_hook(argv: Sequence[str], stdin: TextIO | None = None) -> int:
    """Run hook ``argv[0]`` with git's arguments ``argv[1:]``; always 0.

    ``stdin`` is where reference-transaction's ref lines are read from
    (default: the process's stdin). Nothing is printed, and no exception
    escapes: see the module docstring for why.
    """
    sink = io.StringIO()
    try:
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            _dispatch(argv, sys.stdin if stdin is None else stdin)
    except BaseException:
        pass  # a hook must never fail the git command it rides on
    return 0
