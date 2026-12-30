# SPDX-License-Identifier: AGPL-3.0-or-later
"""The daily cleanup: old work-in-progress refs go, and the repository is packed.

Scratch, job, claim and result refs are what smart-test's remote runs and the worker
leave behind; none is history. One older than ``cleanup_days`` is removed. Its age is
the time it was last pushed (``post-receive`` records it) or written by the worker; a
ref with no recorded time is given one now, so it is removed that many days after it
was first seen, never on sight.

The worker's run directories (a log and a result each; the clone is removed when its
run ends) go at the same age.

An approval the worker has spent is removed by the worker, at the merge. What is left
for this script: one that no longer counts (:func:`hglab.approvals.counted`: a merge
spent its change, or it has no record), one whose commit is in the trunk, and any
approval after ``approval_days``. Until then an approval is kept, because a branch may
be waiting on it. None is removed within :data:`GRACE` of being pushed or first seen:
this runs beside the hooks, and an approval whose ref has landed and whose record is a
moment behind looks, for that moment, like one with no record. The owner's words to
the sync job (a waiver, ``refs/approvals/sync-waive/...``, and the dismissal of a kept
tip, ``refs/approvals/sync-dismiss/...``) are no approvals of a change: a waiver names
a commit that is in the trunk already, and a dismissal one the sync job may not have
read yet. Each is kept its full ``approval_days``.

Refs are removed with ``git update-ref -d``, which no hook sees: the guard refuses
these deletions to every pusher, and this is the one place they happen.
"""

from __future__ import annotations

import sys
import time

from . import approvals, gitio, hooks, jobqueue, worker
from .config import Config, load, share_state

DAY = 86400.0
#: How long an approval is left alone after it was pushed, or first seen with no record.
GRACE = 3600.0


def run(config: Config, now: float | None = None, *, pack: bool = True) -> list[str]:
    """Remove what is due; the refs removed, sorted."""
    moment = time.time() if now is None else now
    repo, removed = config.repo, []
    with hooks.locked(config.state_dir / "ref-times.lock"):
        times = hooks.read_ref_times(config.state_dir)
        live: dict[str, float] = {}
        for prefix in hooks.AGED:
            for ref in gitio.refs_under(repo, prefix):
                seen = times.get(ref, moment)
                if moment - seen > config.cleanup_days * DAY:
                    gitio.git(repo, "update-ref", "-d", ref)
                    removed.append(ref)
                else:
                    live[ref] = seen
        pushed: dict[str, float] = {}
        for record in jobqueue.read_records(hooks.approvals_record(config.state_dir)):
            pushed[str(record.get("ref"))] = float(record.get("at", moment))
        trunk = f"refs/heads/{config.trunk}"
        listed = gitio.refs_under(repo, "refs/approvals/")
        counted = approvals.counted(config)     # after the list: see GRACE
        for ref, commit in listed.items():
            seen = pushed.get(ref, times.get(ref, moment))
            old = moment - seen > config.approval_days * DAY
            waiver = ref.startswith(("refs/approvals/sync-waive/",
                                     "refs/approvals/sync-dismiss/"))
            done = not waiver and moment - seen > GRACE and (
                ref not in counted or gitio.is_ancestor(repo, commit, trunk))
            if old or done:
                gitio.git(repo, "update-ref", "-d", ref)
                removed.append(ref)
            elif ref not in pushed:
                live[ref] = seen
        hooks.write_ref_times(config.state_dir, live)
    if config.work_dir.is_dir():
        for directory in sorted(config.work_dir.glob("run-*")):
            if moment - directory.stat().st_mtime > config.cleanup_days * DAY:
                worker.remove_tree(directory, config.work_dir)
    if pack:
        gitio.git(repo, "gc", "--quiet")
    return sorted(removed)


def main(argv: list[str] | None = None) -> int:
    del argv
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    share_state()
    removed = run(load())
    for ref in removed:
        print(f"removed {ref}")
    print(f"cleanup: {len(removed)} ref(s) removed")
    return 0
