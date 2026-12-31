#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Say at session start how far GitHub is behind the repository this checkout merges into.

WHEN IT APPLIES. Only in a checkout whose ``origin`` is not GitHub's and which
names GitHub with a remote called ``github``: there a merge lands at origin
first, and a job on origin's machine publishes it to GitHub afterwards
(``scripts/homelab/sync``). In every other checkout this prints nothing and
makes no network call. The rule is the one ``scripts/lib/forge-remote.sh``
states; it is restated here in a few lines because a hook gets no shell
library and no virtualenv.

WHERE THE STATE COMES FROM. That job writes one JSON record at
``refs/sync/status`` after every run: how the run ended, both trunks' commits,
how many commits origin is ahead, when the two were last brought level, and
what is waiting on a person. This module fetches that one ref (bounded by
``FETCH_TIMEOUT``, its process group killed on timeout) into
``refs/hg-sync/status`` and reads it with local git. If the fetch fails the
copy already here is read and the line says it was not refreshed.

WHAT IT SAYS. One line, its parts joined with ``; ``, or nothing. Nothing is
the usual case: the two trunks level, or origin a few commits ahead for a few
minutes, which is what a job that runs every five minutes looks like.

Always said, whatever the lag, because each one waits for somebody:

* ``blocked``: a check the job runs before it publishes is red. The check,
  the commit and since when;
* ``disputed``, ``fallback``, ``push-refused``: the job would not or could not
  publish, with its own sentence;
* a re-queued branch that is not merged, and a commit that was merged at
  origin once and is in its trunk no longer;
* anything a run said once for the record (``told``).

Said past a threshold:

* GitHub reachable, and the trunks have not been level for ``LAG_MINUTES``,
  or origin is ``LAG_COMMITS`` or more ahead: a warning, with the job's last
  ending when that was not a success;
* GitHub not reachable: one plain line with the lag, and a warning once the
  trunks have not been level for ``UNREACHABLE_HOURS``;
* the job has never once brought the two level: a warning, whatever the
  lag, since there is then nothing to measure a lag from;
* the record itself is older than ``STALE_MINUTES``, counted from when the
  run that wrote it ENDED (``ended_at``; a record without it, from when the
  run began): the job is not running, or one run is taking that long. Not
  said when the fetch failed, since an old copy is then all there is.

"Level" is read from the two commits the record names when they are the same,
whatever the ending was called: after both trunks moved, the job sets origin's
trunk to GitHub's and its ending is not one of the level ones.

A copy that could not be refreshed is marked as such, and its lengths of time
are measured to the moment it was written, not to now.

When the state cannot be read: "Sync status not checked: <reason>." It never
raises and always exits 0: a session must start. ``CI`` or
``HG_SKIP_SYNC_NUDGE`` set: no fetch, no line.
"""

from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

REMOTE_REF = "refs/sync/status"
LOCAL_REF = "refs/hg-sync/status"
#: Seconds the one fetch may take. The hook that runs this shares 5 s with the
#: scheduled-run line and prints nothing at all when they run out.
FETCH_TIMEOUT = 1.0
GIT_TIMEOUT = 2.0

#: GitHub reachable and the trunks not level for this long, or this far apart.
LAG_MINUTES = 60
LAG_COMMITS = 20
#: GitHub not reachable for this long.
UNREACHABLE_HOURS = 12
#: The job writes a record every five minutes; one this old means it is not running.
STALE_MINUTES = 15

#: Endings after which the two trunks are level.
LEVEL = frozenset({"in-sync", "brought-home", "published"})
#: Endings that are always said, with the job's own sentence.
WAITS_FOR_SOMEBODY = ("disputed", "fallback", "push-refused")

_GITHUB = re.compile(r"^(https?://([^/@]+@)?|ssh://([^/@]+@)?|[^/@:]+@)(ssh\.)?github\.com([:/]|$)")
_REPO_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
             "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX")


def not_checked(reason: str) -> str:
    return f"Sync status not checked: {reason}."


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _REPO_ENV}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(root: Path, *args: str, timeout: float = GIT_TIMEOUT) -> Optional[str]:
    """stdout of the git command, or None when it failed or outran ``timeout``. Runs in
    its own process group, killed whole on timeout, so no transport outlives it."""
    command = ["git", "-C", str(root), *args]
    try:
        proc = subprocess.Popen(  # noqa: S603 -- git, with arguments this module wrote
            command, cwd=root, env=_env(), stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, errors="replace", start_new_session=True)
    except OSError:
        return None
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:  # pragma: no cover -- the group ended between the timeout and the kill
            pass
        proc.communicate()
        return None
    return out if proc.returncode == 0 else None


def applies(root: Path) -> bool:
    """Whether this checkout merges at an origin that is not GitHub's and names GitHub
    with a remote called ``github``."""
    origin = _git(root, "remote", "get-url", "origin")
    if origin is None or _GITHUB.match(origin.strip()):
        return False
    return _git(root, "remote", "get-url", "github") is not None


def refresh(root: Path) -> bool:
    """One bounded fetch of the record; True when it succeeded."""
    return _git(root, "fetch", "-q", "origin", f"+{REMOTE_REF}:{LOCAL_REF}",
                timeout=FETCH_TIMEOUT) is not None


def read_record(root: Path) -> Optional[dict[str, Any]]:
    """The record as last fetched, or None when there is none or it is no JSON object."""
    text = _git(root, "cat-file", "blob", LOCAL_REF)
    if text is None:
        return None
    try:
        record = json.loads(text)
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def _number(value: Any) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _span(seconds: float) -> str:
    """A length of time, coarse and rounded down: it must not read as fresher than it is."""
    minutes = max(0, math.floor(seconds / 60))
    if minutes < 120:
        return f"{minutes} min"
    hours = minutes // 60
    return f"{hours} h" if hours < 48 else f"{hours // 24} days"


def _short(text: Any, limit: int = 200) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[:limit - 1] + "…"


def _said(text: str) -> str:
    """The text as this module prints it: what the standard output cannot encode is
    replaced, so a record that holds stray bytes still gives a line."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    return text.encode(encoding, "replace").decode(encoding, "replace")


def compute_line(record: Optional[dict[str, Any]], *, now: float, refreshed: bool) -> str:
    """The session-start line for this record, or '' when there is nothing to say."""
    if record is None:
        how = ("the record at origin is not one this script can read" if refreshed
               else "the record could not be fetched (origin did not answer, or has none) and no copy is here")
        return not_checked(f"{how} (git fetch origin {REMOTE_REF})")
    state = str(record.get("state") or "")
    trunk = str(record.get("trunk") or "dev")
    started = _number(record.get("at"))
    written = _number(record.get("ended_at"))
    if written is None:
        written = started
    # A copy that could not be refreshed says how things stood when it was written,
    # so its lengths of time are measured to that moment and not to now.
    asof = now if refreshed or written is None else written
    level_at = _number(record.get("last_success_at"))
    ahead = record.get("ahead") if isinstance(record.get("ahead"), int) else None
    reachable = record.get("github_reachable") is not False
    here, there = record.get("here"), record.get("github")
    # Level by the two commits themselves, whatever the ending was called: after both
    # trunks moved the job SETS origin's to GitHub's, and those endings are not in LEVEL.
    level_now = state in LEVEL or (isinstance(here, str) and bool(here) and here == there)
    waits = state in WAITS_FOR_SOMEBODY
    detail = _short(record.get("detail"), 600 if waits else 200)
    parts: list[str] = []

    if refreshed and written is not None and now - written > STALE_MINUTES * 60:
        parts.append(f"WARNING: the sync job's last record is {_span(now - written)} old "
                     f"(it ended {state or 'with no state'}): the job is not running, or one "
                     "run of it is taking that long")

    blocked = record.get("blocked")
    is_blocked = isinstance(blocked, dict) and bool(blocked)
    if is_blocked:
        since = _number(blocked.get("since"))
        parts.append(
            f"sync BLOCKED: {blocked.get('check', 'a check')} red at "
            f"{str(blocked.get('tip') or '')[:8] or 'a commit not named'}"
            + (f" for {_span(asof - since)}" if since is not None else "")
            + ": nothing merged at origin since is on GitHub")
    elif waits:
        parts.append(f"sync {state}: {detail or 'no reason recorded'}")

    waiting = [f"{entry.get('branch')} ({entry.get('state')})"
               for entry in record.get("requeued") or [] if isinstance(entry, dict)]
    kept = [str(ref) for ref in record.get("stranded") or []]
    if waiting:
        parts.append("re-queued and not merged: " + ", ".join(waiting))
    if kept:
        parts.append(f"{len(kept)} kept tip(s), of commits merged at origin once and not in "
                     f"{trunk} now: " + ", ".join(kept))
    parts.extend(f"the sync job says: {_short(said)}" for said in record.get("told") or [])

    if ahead:
        behind = f"origin's {trunk} is {ahead} commit(s) ahead of GitHub's"
    elif ahead == 0:
        behind = f"origin's {trunk} holds nothing GitHub's lacks, as far as origin knows"
    else:
        behind = "how far apart the two are is not recorded"
    apart = asof - level_at if level_at is not None else None
    when = "ago" if asof == now else "before that copy was written"
    level = f"the two were last level {_span(apart)} {when}" if apart is not None else (
        "the job has never brought the two level")
    ending = f" (the job's last ending: {state}: {detail})" if state and not waits else ""
    if level_now:
        pass
    elif not reachable and apart is not None:
        # Said beside a block too: with GitHub out of reach nothing it merged comes
        # home either, and no scheduled verdict, which the block does not say.
        if apart >= UNREACHABLE_HOURS * 3600:
            parts.append(f"WARNING: GitHub is not reachable from origin, and {level}; {behind}")
        elif ahead:
            parts.append(f"GitHub is not reachable from origin; {behind}; {level}")
    elif is_blocked:
        pass                    # the BLOCKED part says it, with since when
    elif apart is None:
        # Never level: a job that has not once succeeded has no lag to measure, and
        # that is not the same as having nothing to say.
        parts.append(f"WARNING: {level}; {behind}{ending}")
    elif apart >= LAG_MINUTES * 60 or (ahead is not None and ahead >= LAG_COMMITS):
        parts.append(f"WARNING: {behind}; {level}{ending}")

    if not parts:
        return ""
    if not refreshed:
        parts.append("as of the copy already here, which could not be refreshed"
                     + (f" ({_span(now - written)} old)" if written is not None else ""))
    return "Sync with GitHub: " + "; ".join(parts)


def main(argv: list[str]) -> int:
    if os.environ.get("CI") or os.environ.get("HG_SKIP_SYNC_NUDGE"):
        return 0
    try:
        root = Path(argv[0]).resolve()
        if not applies(root):
            return 0
        refreshed = refresh(root)
        line = compute_line(read_record(root), now=time.time(), refreshed=refreshed)
    except Exception as exc:  # a session must never fail to start over this
        line = not_checked(f"unexpected {type(exc).__name__}")
    if line:
        try:
            print(_said(line))
        except OSError:  # pragma: no cover -- stdout closed by the caller
            pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
