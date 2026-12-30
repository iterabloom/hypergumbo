# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two things the worker reads from a path-triggered workflow file.

A workflow that runs only when certain files change (``when: - path: [...]``)
says so in its own file, and the worker has no YAML reader (these scripts use
the standard library alone). It needs two facts of such a file, as the trunk
holds it: WHICH changed files start it, and WHICH steps it has, so that a run
that left one out is not taken for a green.

Read by shape, and nothing is guessed: the top-level ``when:`` is a block list
whose items may hold ``path:`` as a block list of plain scalars, and the
top-level ``steps:`` is a block list whose items begin ``- name: <word>``.
That is the shape of every path-triggered file of this repository, and a test
holds the reader to them. Anything else under those keys (a flow list
``[a, b]``, ``path:`` as a mapping with ``include`` / ``exclude``, a quoted or
multi-line scalar, a tab) raises :class:`Unreadable`: the worker then says the
file cannot be read and does not merge, since a workflow it cannot read is one
it cannot say was satisfied.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


class Unreadable(ValueError):
    """The file does not have the shape this reader knows."""


@dataclass(frozen=True)
class PathWorkflow:
    #: The globs of every ``path:`` list under ``when:``, in file order.
    paths: tuple[str, ...]
    #: The names of the file's steps, in file order.
    steps: tuple[str, ...]


_PLAIN = re.compile(r"[A-Za-z0-9_.*/@+-][A-Za-z0-9_.*/@+ -]*\Z")
_KEY = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*):(?:\s+(.*))?\Z")


def _lines(text: str) -> list[tuple[int, str]]:
    """``(indent, content)`` of every line that says something."""
    out = []
    for number, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw:
            raise Unreadable(f"line {number}: a tab")
        body = raw.rstrip()
        stripped = body.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        out.append((len(body) - len(stripped), stripped))
    return out


def _block(lines: list[tuple[int, str]], key: str) -> list[tuple[int, str]]:
    """The lines under the top-level ``key:``; empty when the file has none."""
    found = [i for i, (indent, content) in enumerate(lines) if indent == 0 and content == f"{key}:"]
    if len(found) > 1:
        raise Unreadable(f"{key}: written twice")
    if not found:
        if any(indent == 0 and content.startswith(f"{key}:") for indent, content in lines):
            raise Unreadable(f"{key}: not a block list")
        return []
    out = []
    for indent, content in lines[found[0] + 1:]:
        if indent == 0:
            break
        out.append((indent, content))
    return out


def _scalar(text: str, where: str) -> str:
    value = text.split(" #", 1)[0].strip()
    if not _PLAIN.match(value):
        raise Unreadable(f"{where}: {text!r} is not a plain word")
    return value


def _paths(when: list[tuple[int, str]]) -> tuple[str, ...]:
    paths: list[str] = []
    index = 0
    while index < len(when):
        indent, content = when[index]
        index += 1
        text = content[2:].lstrip() if content.startswith("- ") else content
        if text.split(":", 1)[0] == "path":
            if text != "path:":
                raise Unreadable(f"when: {content!r}: path is not a block list")
            # A list item's own keys sit two columns in from its dash.
            key_indent = indent + (len(content) - len(text))
            taken = 0
            while index < len(when) and when[index][0] > key_indent:
                item = when[index][1]
                if not item.startswith("- "):
                    raise Unreadable(f"when: path: {item!r} is not a list item")
                paths.append(_scalar(item[2:], "when: path"))
                index += 1
                taken += 1
            if not taken:
                raise Unreadable("when: path: holds nothing")
    return tuple(paths)


def _steps(steps: list[tuple[int, str]]) -> tuple[str, ...]:
    if not steps:
        raise Unreadable("steps: none")
    item_indent = steps[0][0]
    names = []
    for indent, content in steps:
        if indent != item_indent:
            continue
        if not content.startswith("- "):
            raise Unreadable(f"steps: {content!r} is not a list item")
        match = _KEY.match(content[2:].lstrip())
        if match is None or match.group(1) != "name" or not match.group(2):
            raise Unreadable(f"steps: {content!r}: a step must begin with its name")
        names.append(_scalar(match.group(2), "steps: name"))
    if len(set(names)) != len(names):
        raise Unreadable("steps: a name is used twice")
    return tuple(names)


def steps_of(text: str) -> tuple[str, ...]:
    """The names of a workflow file's steps, for a file that does not run by path.
    Raises :class:`Unreadable`."""
    return _steps(_block(_lines(text), "steps"))


def read(text: str) -> PathWorkflow:
    """What starts the workflow, and its steps. Raises :class:`Unreadable`."""
    lines = _lines(text)
    paths = _paths(_block(lines, "when"))
    if not paths:
        raise Unreadable("when: no path list: the file does not run by path")
    return PathWorkflow(paths=paths, steps=_steps(_block(lines, "steps")))
