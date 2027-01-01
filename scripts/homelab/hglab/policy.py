# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who may push which ref: the rule the ``pre-receive`` guard applies.

One function, :func:`decide`, and it permits by naming: a ref no rule below names is
refused, and so is a pusher the settings do not name. First, for every pusher:

* A REF NAME HOLDS ONLY ASCII LETTERS, DIGITS AND ``. _ + @ = / -``. git allows far
  more (a no-break space, a byte that is not UTF-8), and each such name is a way round
  a reader further on: a list split at white space, a decoder that stops. Refusing them
  here means no later reader has to be right about them.

Then the rules, in the order they are tried:

==========================  ================================================
ref                         who
==========================  ================================================
``refs/heads/<protected>``  nobody (``dev``, ``main``, ``badges``): the worker
                            and the sync job set them, with ``git update-ref``,
                            which runs no hook. Nor a branch UNDER such a name
                            (``main/x``): it would stand in the way of ``main``
``refs/heads/sync-requeue[/*]``  nobody: the sync job's own branches, which it
                            moves and removes; a pushed one would be taken
                            for one of them
``refs/heads/HEAD[/*]``     nobody: beside a branch ``HEAD/x`` no clone of this
                            repository can be made (a clone keeps the remote's
                            ``HEAD`` under that name), and the worker clones
``refs/tags/*``             nobody: tags come home from GitHub, read-only
``refs/notes/*``            nobody: a note is the worker's record of a green
``refs/jobs/worker/*``      nobody: a runner trusts a job's kind from this name
``refs/cache/*``            nobody: the worker publishes the package cache
``refs/results/heads[/*]``  nobody: the worker's record of how a branch ended
``refs/waiting/*``          nobody: the worker's word on the branches it holds back
``refs/sync/*``             nobody: the sync job's record of where GitHub stands
``refs/github/*``           nobody: GitHub's trunk as the sync job last fetched it
``refs/approvals/*``        the owner alone, to create or move; nobody deletes
``refs/heads/*``            the owner and an agent, to create, move or delete
``refs/scratch/<id>/*``     the pusher whose id it is (not a runner)
``refs/jobs/<id>/*``        the same
``refs/claims/<a>/<b>/<n>`` a runner, and only to CREATE: a claim that exists
                            is refused, so of two runners racing for one shard
                            exactly one wins. The claim must be an object of the
                            claimant's own making: a second push of the SAME
                            object is no update to git, which reports success
                            and runs no hook
``refs/results/<a>/<b>/<n>`` a runner, to create or move
==========================  ================================================

Claims and results have exactly that shape (a job's two names and a shard number), so
no ref of one can stand where another needs a directory.

Without the guard anyone who can push could move ``dev`` past the tests, or write the
note that says a commit was green.
"""

from __future__ import annotations

import re

from .config import Config
from .gitio import ZERO

#: The branches the sync job queues for commits a reset took out of the trunk.
SYNC_BRANCHES = "sync-requeue"
REF_NAME = re.compile(r"refs/[A-Za-z0-9][A-Za-z0-9._+@=/-]*\Z")
_SHARD = re.compile(r"refs/(?:claims|results)/[^/]+/[^/]+/[0-9]+\Z")
_NOBODY = (
    ("refs/tags", "tags are set by the sync job, from GitHub"),
    ("refs/notes", "notes are written by the worker"),
    ("refs/jobs/worker", "the worker's own jobs are written by the worker"),
    ("refs/cache", "the package cache is published by the worker"),
    ("refs/results/heads", "a branch's result is written by the worker"),
    ("refs/waiting", "which branches wait, and why, is written by the worker"),
    ("refs/sync", "the sync job's record is written by the sync job"),
    ("refs/github", "GitHub's refs are fetched by the sync job"),
)


def _under(ref: str, space: str) -> bool:
    """Whether ``ref`` is ``space`` itself or anything beneath it."""
    return ref == space or ref.startswith(f"{space}/")


def decide(config: Config, pusher: str, ref: str, old: str, new: str) -> str:
    """``""`` when ``pusher`` may make this update; otherwise the reason it is refused."""
    role = config.role_of(pusher)
    if not role:
        return f"pusher {pusher or '<none>'!r} is not known here"
    if not REF_NAME.match(ref):
        return "a ref name here holds ASCII letters, digits and . _ + @ = / - only"
    deleting, creating = new == ZERO, old == ZERO
    for space, why in _NOBODY:
        if _under(ref, space):
            return why
    if ref.startswith("refs/heads/"):
        branch = ref[len("refs/heads/"):]
        for protected in config.protected:
            if _under(branch, protected):
                return (f"{protected} is moved by the worker and the sync job, never by a "
                        "push, and no branch may stand under its name")
        if _under(branch, SYNC_BRANCHES):
            return ("the sync job queues, moves and removes these itself; fetch one and "
                    "push it under a name of your own")
        if _under(branch, "HEAD"):
            return "a branch named HEAD, or under that name, stops this repository being cloned"
        if role == "runner":
            return "a runner pushes claims and results, not branches"
        return ""
    if ref.startswith("refs/approvals/"):
        if role != "owner":
            return "only the owner approves"
        if deleting:
            return "an approval is removed by the cleanup, not by a push"
        return ""
    for space in ("refs/scratch/", "refs/jobs/"):
        if ref.startswith(space):
            if role == "runner":
                return "a runner pushes claims and results only"
            if not ref.startswith(f"{space}{pusher}/"):
                return f"{space}{pusher}/ is this pusher's own; {ref} is not under it"
            return ""
    if ref.startswith(("refs/claims/", "refs/results/")):
        what = "claim" if ref.startswith("refs/claims/") else "result"
        if role != "runner":
            return "only a runner claims" if what == "claim" else "only a runner pushes a result"
        if not _SHARD.match(ref):
            return f"a {what} is refs/{what}s/<job>/<number>/<shard number>"
        if deleting:
            return f"a {what} is removed by the cleanup, not by a push"
        if what == "claim" and not creating:
            return "this claim already exists: another runner has it"
        return ""
    return "no rule allows a push to this ref"
