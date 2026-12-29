# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two hooks of the homelab repository.

``pre-receive`` is the guard. git gives it every ref a push would change, as
``<old> <new> <ref>`` lines, and it refuses the whole push if :func:`hglab.policy.decide`
refuses any one of them: a push is one act, and half of one applied is a state nobody
asked for. The pusher is read from ``HG_PUSHER``, which the SSH server sets from the
key that authenticated; a push with no such variable is refused.

A LINE THE GUARD CANNOT READ REFUSES THE PUSH; IT IS NEVER SKIPPED. git allows a ref
name to hold a no-break space or bytes that are not text at all. A reader that split
each line at any white space and passed over the lines that did not come to three
words would never judge such a ref, whoever pushed it. So the lines are read as bytes,
must be ASCII, and must be exactly two object names and a ref name with one space
between; anything else is refused before any rule is asked (:func:`updates`).

``post-receive`` runs after the refs have moved, while the pusher's ``git push`` still
waits. It ONLY RECORDS, and returns: a pipeline run here would hang the push, and a
dropped SSH session could kill it between moving the trunk and writing the note. It

* queues every branch that was pushed (not the protected ones, not deletions);
* records every approval or waiver ref with who pushed it, when, and WHAT CHANGE it is
  of as the trunk stands at that moment (``approvals.jsonl``;
  :func:`hglab.approvals.record_for_push`), and queues it, so the worker takes up what
  was waiting. The record is what lets the worker and the sync job say by whom and of
  what: a ref that reached ``refs/approvals/`` any other way has no record, and counts
  for nothing. The push is told what was recorded, or why the approval does not count;
* notes when a scratch, job, claim or result ref was pushed (``ref-times.json``),
  which is the age the daily cleanup goes by.

Neither hook runs for the worker's or the sync job's own ``git update-ref``: git runs
hooks for a push, and those are not pushes.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator, TextIO

from . import approvals, jobqueue, policy
from .config import PUSHER_VARIABLE, Config
from .gitio import ZERO

#: The namespaces whose refs the cleanup removes by age.
AGED = ("refs/scratch/", "refs/jobs/", "refs/claims/", "refs/results/")
_OBJECT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")


def updates(stream: Iterable[bytes | str]) -> tuple[list[tuple[str, str, str]], list[str]]:
    """``(old, new, ref)`` for each line git gives a receive hook, and the lines that
    are not such a line (shown as Python shows them, so nothing in them is hidden)."""
    found, unread = [], []
    for raw in stream:
        data = raw if isinstance(raw, bytes) else raw.encode("utf-8", "surrogateescape")
        data = data[:-1] if data.endswith(b"\n") else data
        if not data:
            continue
        try:
            parts = data.decode("ascii").split(" ")
        except UnicodeDecodeError:
            unread.append(repr(data))
            continue
        if (len(parts) == 3 and _OBJECT.match(parts[0]) and _OBJECT.match(parts[1])
                and parts[2] and parts[2].isprintable()):
            found.append((parts[0], parts[1], parts[2]))
        else:
            unread.append(repr(data))
    return found, unread


def pre_receive(config: Config, stream: Iterable[bytes | str], environ: dict[str, str],
                err: TextIO = sys.stderr) -> int:
    pusher = environ.get(PUSHER_VARIABLE, "")
    read, unread = updates(stream)
    for line in unread:
        print(f"refused: a line of this push is not '<old> <new> <ref>' in plain ASCII: "
              f"{line}", file=err)
    refused = [(ref, why) for old, new, ref in read
               if (why := policy.decide(config, pusher, ref, old, new))]
    for ref, why in refused:
        print(f"refused: {ref}: {why}", file=err)
    if refused or unread:
        print("Nothing in this push was applied.", file=err)
        return 1
    return 0


def approvals_record(state_dir: Path) -> Path:
    return approvals.record_file(state_dir)


def ref_times_file(state_dir: Path) -> Path:
    return state_dir / "ref-times.json"


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on ``path`` (made if need be) for the body. Two pushes run
    their hooks at once, and the cleanup rewrites the same file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def read_ref_times(state_dir: Path) -> dict[str, float]:
    path = ref_times_file(state_dir)
    if not path.is_file():
        return {}
    try:
        times = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return {str(k): float(v) for k, v in times.items()} if isinstance(times, dict) else {}


def write_ref_times(state_dir: Path, times: dict[str, float]) -> None:
    path = ref_times_file(state_dir)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(times, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def note_ref_times(state_dir: Path, refs: Iterable[str], now: float) -> None:
    """Record ``now`` as when each of ``refs`` was last written."""
    wanted = list(refs)
    if not wanted:
        return
    with locked(state_dir / "ref-times.lock"):
        times = read_ref_times(state_dir)
        times.update(dict.fromkeys(wanted, now))
        write_ref_times(state_dir, times)


def post_receive(config: Config, stream: Iterable[bytes | str], environ: dict[str, str],
                 now: float | None = None, err: TextIO = sys.stderr) -> int:
    pusher = environ.get(PUSHER_VARIABLE, "")
    moment = time.time() if now is None else now
    aged = []
    read, _unread = updates(stream)   # an unread line was refused by the guard
    for _old, new, ref in read:
        if new == ZERO:
            continue
        if ref.startswith("refs/heads/"):
            branch = ref[len("refs/heads/"):]
            if branch not in config.protected:
                jobqueue.enqueue(config.state_dir, {"kind": "branch", "branch": branch,
                                                    "tip": new, "pusher": pusher})
        elif ref.startswith("refs/approvals/"):
            record = approvals.record_for_push(config, ref, new, pusher, moment)
            jobqueue.append_record(approvals_record(config.state_dir), record)
            for line in approvals.said_to_pusher(config, record):
                print(line, file=err)     # git shows the pusher what a hook writes here
            jobqueue.enqueue(config.state_dir, {"kind": "approval", "ref": ref,
                                                "commit": new, "pusher": pusher})
        elif ref.startswith(AGED):
            aged.append(ref)
    note_ref_times(config.state_dir, aged, moment)
    return 0
