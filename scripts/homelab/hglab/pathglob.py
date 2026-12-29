# SPDX-License-Identifier: AGPL-3.0-or-later
"""Path patterns: ``*`` within one directory, ``**`` across directories.

Two readers share the wildcard rules: the ``CODEOWNERS`` reader and the worker's test of
whether a change is "a change to code". ``**/`` matches no directory at all as well as
several, so ``**/*.py`` matches ``a.py`` at the top.

A pattern is matched against the WHOLE of a path, and a wildcard matches any character a
file name can hold, a newline among them: a path nobody expected must not fall between
two patterns.
"""

from __future__ import annotations

import re


def core(body: str) -> str:
    """The regular expression text for a pattern's wildcards, with no anchors."""
    out = []
    i = 0
    while i < len(body):
        if body.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif body.startswith("**", i):
            out.append(".*")
            i += 2
        elif body[i] == "*":
            out.append("[^/]*")
            i += 1
        elif body[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(body[i]))
            i += 1
    return "".join(out)


def compiled(expression: str) -> re.Pattern[str]:
    """A whole-path matcher for regular expression text built from :func:`core`."""
    return re.compile(rf"(?:{expression})\Z", re.DOTALL)


def matches(pattern: str, path: str) -> bool:
    """Whether the whole of ``path`` matches ``pattern``."""
    return compiled(core(pattern)).match(path) is not None


def any_match(patterns: tuple[str, ...], path: str) -> bool:
    return any(matches(pattern, path) for pattern in patterns)
