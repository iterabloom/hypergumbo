# SPDX-License-Identifier: AGPL-3.0-or-later
"""Flag mechanical commits and exclude generated or vendored paths (ADR-0065 §8).

A formatter adoption, a license-header sweep or a mass rename touches many
files without changing what the code does. Counted as churn, one such commit
can top a whole quarter. They are FLAGGED, never dropped silently: the report
lists each with its reason, leaves it out of the cells by default, and puts
it back on ``--include-mechanical``.

Two reasons, checked in this order:

* ``blame-ignore-revs``: the commit is listed in the repository's
  ``.git-blame-ignore-revs`` at HEAD, where a project records exactly the
  commits ``git blame`` should look through.
* ``wide-symmetric``: the commit edits at least :data:`WIDE_FILES` existing
  files and in at least :data:`SYMMETRIC_SHARE` of them the lines added and
  deleted are within :data:`SYMMETRY` of each other. That is the shape a
  formatter leaves: every line rewritten in place. The thresholds are first
  settings; ADR-0065 asks for data from more than one repository to set them.

GENERATED AND VENDORED PATHS are judged by
:func:`hypergumbo_core.supply_chain.tier_by_path`, the supply-chain tiers'
path-only rule (no file read): tier ``DERIVED`` is ``generated``, tier
``EXTERNAL_DEP`` is ``vendored``. The report keeps their lines as their own
count, so the exclusion is visible. A file the full classifier would catch
only by reading it (a minified bundle with an ordinary name) is not caught;
nor is a machine-written file with an ordinary name, which the user names
with ``--exclude`` (reported as ``pattern``).
"""
from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
from typing import Iterable, Optional

from ..supply_chain import Tier, tier_by_path
from .history import Commit, HistoryError, run_git

WIDE_FILES = 20
SYMMETRY = 0.8
SYMMETRIC_SHARE = 0.9
IGNORE_REVS_FILE = ".git-blame-ignore-revs"


def ignore_revs(repo: Path) -> set[str]:
    """The full SHAs listed in ``.git-blame-ignore-revs`` at HEAD; empty if there is none."""
    try:
        text = run_git(repo, "show", f"HEAD:{IGNORE_REVS_FILE}")
    except HistoryError:
        return set()
    revs = set()
    for line in text.decode("utf-8", errors="replace").splitlines():
        word = line.split("#", 1)[0].strip()
        if len(word) == 40 and all(c in "0123456789abcdef" for c in word.lower()):
            revs.add(word.lower())
    return revs


def _symmetric(added: int, deleted: int) -> bool:
    high = max(added, deleted)
    return high > 0 and min(added, deleted) / high >= SYMMETRY


def mechanical_reason(commit: Commit, ignored: Iterable[str] = ()) -> Optional[str]:
    """Why ``commit`` is mechanical, or ``None``."""
    if commit.sha in set(ignored):
        return "blame-ignore-revs"
    edited = [
        f for f in commit.files
        if f.status in ("M", "R", "T") and f.added is not None and f.deleted is not None
        and f.lines > 0
    ]
    if len(edited) < WIDE_FILES:
        return None
    symmetric = sum(1 for f in edited if _symmetric(f.added or 0, f.deleted or 0))
    return "wide-symmetric" if symmetric >= SYMMETRIC_SHARE * len(edited) else None


def excluded_reason(path: str, patterns: Iterable[str] = ()) -> Optional[str]:
    """Why ``path`` is left out of the cells, else ``None``.

    ``generated`` or ``vendored`` for a path the tiers place there by path
    alone; ``pattern`` for a path matching one of the user's ``--exclude``
    patterns (``fnmatchcase``, where ``*`` also crosses ``/``), for files a path
    rule cannot know are machine-written, such as a manifest a tool rewrites
    on every change.
    """
    if any(fnmatchcase(path, pattern) for pattern in patterns):
        return "pattern"
    tier = tier_by_path(path)
    if tier is Tier.DERIVED:
        return "generated"
    if tier is Tier.EXTERNAL_DEP:
        return "vendored"
    return None
