# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner's approvals: what one is of, when it counts, and how it is spent.

An approval is a ref ``refs/approvals/<commit>`` that points at that commit, pushed with
the owner's key. The guard lets nobody else push one, and ``post-receive`` records each
push (:func:`record_for_push`). The rules, each there because its absence was a way to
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
* IT IS OF THE CHANGE THE OWNER WAS SHOWN. When the worker holds a change for approval it
  reports which files need it, and keeps that report (:func:`report`). An approval of a
  commit the worker has reported counts only if the change the commit makes when the
  approval is pushed is the change of EVERY report of that commit. The owner may approve
  from a report made before the trunk moved under the commit; the same stacked commit
  then makes a bigger change than the report listed, and the approval is not of that.
  A commit reported as two different changes cannot be approved at all: a new commit
  can. Either way the push itself tells the owner what was recorded, or why it does not
  count (:func:`said_to_pusher`).
* IT COUNTS ONLY WITH A RECORD THAT AN OWNER PUSHED IT, and only while the ref is still
  there, named for the commit it points at.
* IT IS SPENT BY THE MERGE IT ALLOWS, AND SO IS EVERY OTHER APPROVAL OF THAT CHANGE
  RECORDED BEFORE THE MERGE (:func:`spend`). Otherwise a change the owner approved, saw
  merged and then reverted could be pushed again by anyone and merge on the old approval,
  or on a second approval of the same change (of its tip before a rebase, say). The
  spent refs are removed at once, so the owner can approve the same commit again.
  "Before" is the ORDER OF THE RECORDS in the file, never a comparison of clock times:
  the hook and the worker each read the clock, and a clock set back between a merge and
  a new approval would make the new one look older than the spending.

NOT CLOSED, and said to the owner at each push: an approval of a commit the worker has
not reported is of the change as it stands at the push. The owner who read the diff
before the trunk moved has approved what the push's own message lists, not what was read.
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
#: How many changed files a record and a message name.
FILES_NAMED = 40


def record_file(state_dir: Path) -> Path:
    return state_dir / "approvals.jsonl"


def spent_file(state_dir: Path) -> Path:
    return state_dir / "approvals-used.jsonl"


def reports_file(state_dir: Path) -> Path:
    return state_dir / "approval-reports.jsonl"


def report(config: Config, commit: str, trunk_at: str, needs: list[str]) -> None:
    """Keep what the worker told the owner about ``commit``: the change it made against
    the trunk at ``trunk_at``, and the files that needed approval."""
    identity = gitio.change_identity(config.repo, trunk_at, commit)
    jobqueue.append_record(reports_file(config.state_dir), {
        "commit": commit, "trunk_at": trunk_at, "identity": identity,
        "needs": needs[:FILES_NAMED], "at": time.time()})


def record_for_push(config: Config, ref: str, commit: str, pusher: str,
                    now: float) -> dict[str, Any]:
    """What ``post-receive`` records for a pushed approval or waiver ref.

    ``identity`` is empty when the approval is of no change that can be merged on it;
    ``why_not`` then says why.
    """
    record: dict[str, Any] = {"ref": ref, "commit": commit, "pusher": pusher, "at": now,
                              "identity": "", "trunk_at": "", "files": [], "why_not": ""}
    if not _COMMIT.match(ref[len(PREFIX):]):
        return record        # a waiver: not an approval of a change
    if ref[len(PREFIX):] != commit:
        record["why_not"] = "the ref is named for one commit and points at another"
        return record
    trunk = f"refs/heads/{config.trunk}"
    try:
        identity = gitio.change_identity(config.repo, trunk, commit)
        record["trunk_at"] = gitio.resolve(config.repo, trunk)
        record["files"] = gitio.changed_files(config.repo, trunk, commit)[:FILES_NAMED]
    except gitio.GitError:
        record["why_not"] = f"the commit has no history in common with {config.trunk}"
        return record
    if not identity:
        record["why_not"] = f"the commit changes nothing against {config.trunk}"
        return record
    reported = {str(r.get("identity")) for r in
                jobqueue.read_records(reports_file(config.state_dir))
                if r.get("commit") == commit}
    if reported - {identity}:
        record["why_not"] = (
            f"the change this commit makes against {config.trunk} as it is now is not the "
            "change that was reported for it when it was held for approval. It needs a "
            "new commit, which will be reported afresh")
        return record
    record["identity"] = identity
    return record


def said_to_pusher(config: Config, record: dict[str, Any]) -> list[str]:
    """What the push tells the owner about the approval just recorded."""
    commit = str(record.get("commit", ""))[:12]
    files = [repr(name)[1:-1] for name in record.get("files", [])]
    listed = ", ".join(files) + (", ..." if len(files) >= FILES_NAMED else "")
    if record.get("identity"):
        return [f"approval recorded: {commit} as a change to {len(files)} file(s) against "
                f"{config.trunk} at {str(record.get('trunk_at'))[:12]}: {listed}",
                "It covers that change, and the same change after a rebase over commits to "
                "other files. Nothing else."]
    if record.get("why_not"):
        lines = [f"APPROVAL NOT COUNTED for {commit}: {record['why_not']}."]
        if files:
            lines.append(f"Against {config.trunk} as it is now it changes: {listed}")
        return lines
    return []


def _owner_records(config: Config) -> dict[tuple[str, str], tuple[int, dict[str, Any]]]:
    """``{(ref, commit): (its place in the file, the record)}`` for the LAST record an
    owner's push left for each."""
    latest: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
    for place, record in enumerate(jobqueue.read_records(record_file(config.state_dir))):
        if config.role_of(str(record.get("pusher", ""))) == "owner":
            latest[(str(record.get("ref")), str(record.get("commit")))] = (place, record)
    return latest


def owner_push(config: Config, ref: str, commit: str) -> dict[str, Any]:
    """The last record of an owner pushing ``ref`` at ``commit``; ``{}`` when no owner
    is on record as having done so. A ref that got there any other way counts for
    nothing, a waiver as much as an approval."""
    found = _owner_records(config).get((ref, commit))
    return found[1] if found else {}


def _spent(config: Config) -> dict[str, int]:
    """``{identity: the number of approval records there were when it was last spent}``."""
    spent: dict[str, int] = {}
    for record in jobqueue.read_records(spent_file(config.state_dir)):
        identity = str(record.get("identity", ""))
        try:
            spent[identity] = max(spent.get(identity, 0), int(record.get("upto", 0)))
        except (TypeError, ValueError):
            continue
    return spent


def counted(config: Config) -> dict[str, dict[str, Any]]:
    """``{ref: its record}`` for every approval that counts now."""
    latest = _owner_records(config)
    spent = _spent(config)
    found = {}
    for ref, commit in gitio.refs_under(config.repo, PREFIX).items():
        if (ref, commit) not in latest:
            continue          # no owner's push is on record for this ref at this commit
        place, record = latest[(ref, commit)]
        identity = str(record.get("identity", ""))
        if identity and place >= spent.get(identity, 0):
            found[ref] = record
    return found


def covering(config: Config, tip: str) -> tuple[str, dict[str, Any]]:
    """The approval that covers ``tip``, as ``(ref, its record)``; ``("", {})`` for none."""
    try:
        wanted = gitio.change_identity(config.repo, f"refs/heads/{config.trunk}", tip)
    except gitio.GitError:
        return "", {}
    if not wanted:
        return "", {}
    for ref, record in sorted(counted(config).items()):
        if record.get("identity") == wanted:
            return ref, record
    return "", {}


def spend(config: Config, ref: str, record: dict[str, Any], tip: str) -> dict[str, Any]:
    """Record that the approval ``ref`` (with the record it was counted by) allowed the
    merge of ``tip``, and remove it and every other approval of the same change; what
    the merge's note says of the approval.

    The record is the one :func:`covering` returned, not one looked up again: the ref
    may have gone since (the cleanup runs beside the worker), and a spending that
    recorded no change would leave every other approval of the change unspent.
    """
    identity = str(record.get("identity", ""))
    upto = len(jobqueue.read_records(record_file(config.state_dir)))
    used = {"ref": ref, "commit": record.get("commit", ""), "identity": identity,
            "approved_at": float(record.get("at", 0.0)),
            "approved_by": str(record.get("pusher", "")), "tip": tip, "upto": upto,
            "at": time.time()}
    jobqueue.append_record(spent_file(config.state_dir), used)
    existing = gitio.refs_under(config.repo, PREFIX)
    for (other, commit), (_place, theirs) in _owner_records(config).items():
        if theirs.get("identity") == identity and existing.get(other) == commit:
            gitio.run(config.repo, "update-ref", "-d", other, commit)
    return used
