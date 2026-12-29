# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner's approvals: what one is of, when it counts, and how it is spent.

An approval is a ref ``refs/approvals/<commit>`` that points at that commit, pushed with
the owner's key. The guard lets nobody else push one, and ``post-receive`` records each
push (:func:`record_for_push`). Three rules, each there because its absence was a way to
merge something the owner had not approved:

* IT IS OF A CHANGE, FIXED WHEN IT IS GIVEN. The record holds the identity of the change
  the commit makes against the trunk AS THE TRUNK STOOD AT THAT MOMENT
  (:func:`hglab.gitio.change_identity`: every changed path, from which content to which).
  A tip is covered when the change IT makes against the trunk NOW has that identity. So
  the approval follows the change through a rebase over commits to other files, and
  through nothing else. In particular it is not "this commit, whatever it now does": a
  commit stacked on an unmerged fix and undoing it changes nothing but its own files
  when approved, and would revert the fix if merged after the fix landed. The identity
  of an approved commit is never worked out again later, for the same reason.
* IT COUNTS ONLY WITH A RECORD THAT AN OWNER PUSHED IT, and only while the ref is still
  there, named for the commit it points at.
* IT IS SPENT BY THE MERGE IT ALLOWS, AND SO IS EVERY OTHER APPROVAL OF THAT CHANGE GIVEN
  BEFORE THE MERGE (:func:`spend`). Otherwise a change the owner approved, saw merged and
  then reverted could be pushed again by anyone and merge on the old approval, or on a
  second approval of the same change (of its tip before a rebase, say). The spent refs
  are removed at once, so the owner can approve the same commit again, and a later
  approval counts because it is later than the spending.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from . import gitio, jobqueue
from .config import Config

PREFIX = "refs/approvals/"
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")


def record_file(state_dir: Path) -> Path:
    return state_dir / "approvals.jsonl"


def spent_file(state_dir: Path) -> Path:
    return state_dir / "approvals-used.jsonl"


def record_for_push(config: Config, ref: str, commit: str, pusher: str,
                    now: float) -> dict[str, Any]:
    """What ``post-receive`` records for a pushed approval or waiver ref."""
    record: dict[str, Any] = {"ref": ref, "commit": commit, "pusher": pusher, "at": now,
                              "identity": "", "trunk_at": ""}
    if _COMMIT.match(ref[len(PREFIX):]):
        trunk = f"refs/heads/{config.trunk}"
        try:
            record["identity"] = gitio.change_identity(config.repo, trunk, commit)
            record["trunk_at"] = gitio.resolve(config.repo, trunk)
        except gitio.GitError:
            pass    # no identity: the approval is of nothing, and covers nothing
    return record


def _spent(config: Config) -> dict[str, float]:
    """``{identity: when a merge last spent it}``."""
    spent: dict[str, float] = {}
    for record in jobqueue.read_records(spent_file(config.state_dir)):
        identity = str(record.get("identity", ""))
        spent[identity] = max(spent.get(identity, 0.0), float(record.get("at", 0.0)))
    return spent


def counted(config: Config) -> dict[str, dict[str, Any]]:
    """``{ref: its record}`` for every approval that counts now."""
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for record in jobqueue.read_records(record_file(config.state_dir)):
        if config.role_of(str(record.get("pusher", ""))) != "owner":
            continue
        key = (str(record.get("ref")), str(record.get("commit")))
        if key not in latest or float(record.get("at", 0.0)) >= float(latest[key].get("at", 0.0)):
            latest[key] = record
    spent = _spent(config)
    found = {}
    for ref, commit in gitio.refs_under(config.repo, PREFIX).items():
        record = latest.get((ref, commit))
        if record is None or ref[len(PREFIX):] != commit or not _COMMIT.match(commit):
            continue
        identity = str(record.get("identity", ""))
        if identity and float(record.get("at", 0.0)) > spent.get(identity, -1.0):
            found[ref] = record
    return found


def covering(config: Config, tip: str) -> str:
    """The approval ref that covers ``tip``, or ``""``."""
    try:
        wanted = gitio.change_identity(config.repo, f"refs/heads/{config.trunk}", tip)
    except gitio.GitError:
        return ""
    if not wanted:
        return ""
    for ref, record in sorted(counted(config).items()):
        if record.get("identity") == wanted:
            return ref
    return ""


def spend(config: Config, ref: str, tip: str) -> dict[str, Any]:
    """Record that approval ``ref`` allowed the merge of ``tip``, and remove it and every
    other approval of the same change; what the merge's note says of the approval."""
    approvals = counted(config)
    record = approvals.get(ref, {})
    identity = str(record.get("identity", ""))
    used = {"ref": ref, "commit": record.get("commit", ""), "identity": identity,
            "approved_at": float(record.get("at", 0.0)),
            "approved_by": str(record.get("pusher", "")), "tip": tip, "at": time.time()}
    jobqueue.append_record(spent_file(config.state_dir), used)
    for other, theirs in approvals.items():
        if theirs.get("identity") == identity:
            gitio.run(config.repo, "update-ref", "-d", other)
    return used
