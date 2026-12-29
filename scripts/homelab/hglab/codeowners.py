# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which changed files need the owner's approval: a reading of ``CODEOWNERS``.

The file is GitHub's format, and GitHub's rule is applied: for each path the LAST
pattern that matches decides, and a pattern with no owner after it takes the path back
out (that is how the tracker's data under ``.agent/`` is left free). A path is governed
when the pattern that decides for it names an owner.

The patterns understood are the ones a path list is written with: ``/dir/`` (everything
under a directory), ``/path/to/file``, the same without the leading slash (matched at
any depth), and ``*`` / ``**`` wildcards.

WHERE THE READER IS UNSURE, THE OWNER IS ASKED. Three rules, none of which the file can
switch off:

* a line this cannot read governs EVERY path, whatever a later line says;
* with no ``CODEOWNERS`` text at all (:data:`None`: the trunk has no such file) every
  path is governed;
* ``CODEOWNERS`` itself is always governed: it is what says who approves the rest.
"""

from __future__ import annotations

import re
from typing import Iterable

from . import pathglob

#: Paths the owner approves whatever the file says.
ALWAYS = ("CODEOWNERS",)


def _regex(pattern: str) -> re.Pattern[str] | None:
    """A matcher for one pattern, or ``None`` when it cannot be read."""
    if not pattern or any(c in pattern for c in "[]!\\"):
        return None
    anchored = pattern.startswith("/")
    body = pattern.lstrip("/")
    directory = body.endswith("/")
    body = body.rstrip("/")
    if not body:
        return None
    start = "" if anchored or "/" in body else "(?:.*/)?"
    end = "/.*" if directory else "(?:/.*)?"
    return pathglob.compiled(start + pathglob.core(body) + end)


def rules(text: str) -> list[tuple[re.Pattern[str] | None, bool]]:
    """``(pattern, has an owner)`` for each rule line, in the file's order."""
    found = []
    for line in text.split("\n"):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        words = line.split()
        found.append((_regex(words[0]), len(words) > 1))
    return found


def governed(changed: Iterable[str], text: str | None) -> list[str]:
    """The changed files that need the owner's approval, in the order given."""
    paths = list(changed)
    if text is None:
        return paths
    table = rules(text)
    if any(pattern is None for pattern, _owned in table):
        return paths
    needs = []
    for path in paths:
        owned = path in ALWAYS
        if not owned:
            for pattern, has_owner in table:
                if pattern is not None and pattern.match(path):
                    owned = has_owner
        if owned:
            needs.append(path)
    return needs
