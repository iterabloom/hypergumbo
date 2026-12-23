# SPDX-License-Identifier: AGPL-3.0-or-later
"""What moving each unit out of the file would cost, per unit and per part.

A part that leaves the file takes its units' outside users with it: every
other file that uses one of them needs a new import, or the file left behind
(the facade) needs a re-export. That is the first cost, counted from the
survey's resolved edges into the unit from other files, split into non-test
files and test files.

Two costs are not edges, and are labelled for how they were found:

* PATCH STRINGS (Python only). A test that patches ``"pkg.big.helper"``
  names the unit's module in a string; when ``helper`` moves, the test
  patches a name that no longer exists, often without failing. They are
  found by a text scan of the survey's Python test files for the quoted
  dotted name, so a string built at run time is missed.
* DECORATORS. A unit carrying a decorator (a ``decorated_by`` edge from it)
  may register itself when its module loads; moving it moves the
  registration to the new module's import time.

None of these weighs in the partition. They are reported so the reader can
judge a part before moving it (ADR-0068 section 6a).
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..paths import is_test_node
from .graph import LINK_EDGE_TYPES
from .units import FileUnits

#: Reads a repository-relative file; ``None`` when it cannot be read.
ReadText = Callable[[str], "str | None"]


def module_name(path: str) -> str | None:
    """The dotted module a Python file is imported as, from its path.

    The part after the last ``src/`` when there is one (the packages'
    layout), else the whole path; ``__init__`` names its package.
    """
    if not path.endswith(".py"):
        return None
    rel = path.rsplit("src/", 1)[-1] if "src/" in path else path
    parts = rel[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts and all(p.isidentifier() for p in parts) else None


#: A name made of word characters and dots only: the scan can read it off the
#: text after the module prefix. Any other name is searched for by itself.
_PLAIN_NAME = re.compile(r"[\w.]+\Z")


def patch_strings(
    module: str, names: Iterable[str], texts: Mapping[str, str],
) -> dict[str, list[str]]:
    """For each name, the files whose text holds ``"<module>.<name>"`` quoted.

    THE RULE: a quote, the module, a dot, the name, then a quote or a dot
    (``"pkg.mod.Thing.method"`` names ``Thing`` and ``Thing.method``).

    ONE PASS PER FILE. Each file is searched once for the quoted module
    prefix; at each place it stands, the run of word characters and dots
    after it is read, and every prefix of that run that ends before a dot or
    the closing quote is looked up among the names. The cost is the number of
    files, not names times files: with a pattern per name, a file of a few
    hundred definitions in a repository of a few thousand test files spent
    most of the command's time here. A name holding any other character
    (``<lambda>``) cannot be read off such a run and keeps its own pattern.
    """
    wanted = sorted(set(names))
    plain = {name for name in wanted if _PLAIN_NAME.match(name)}
    prefix = re.compile(r"[\"']" + re.escape(f"{module}.") + r"([\w.]*)")
    other = {
        name: re.compile(r"[\"']" + re.escape(f"{module}.{name}") + r"(?:[\"'.])")
        for name in wanted if name not in plain
    }
    files_of: dict[str, set[str]] = {}
    for path, text in texts.items():
        seen = {name for name, word in other.items() if word.search(text)}
        for at in prefix.finditer(text):
            run = at.group(1)
            after = text[at.end():at.end() + 1]
            for end in range(1, len(run) + 1):
                following = run[end] if end < len(run) else after
                if following in ("\"", "'", ".") and run[:end] in plain:
                    seen.add(run[:end])
        for name in seen:
            files_of.setdefault(name, set()).add(path)
    return {name: sorted(files_of[name]) for name in wanted if name in files_of}


def unit_costs(
    nodes: Sequence[Mapping[str, Any]], edges: Sequence[Mapping[str, Any]],
    fu: FileUnits, read_text: ReadText | None = None,
) -> dict[str, dict[str, Any]]:
    """Per unit id: outside users (non-test and test), patch strings, decorators."""
    by_id = {str(n.get("id")): n for n in nodes}
    users: dict[str, set[str]] = defaultdict(set)
    test_users: dict[str, set[str]] = defaultdict(set)
    decorators: dict[str, int] = defaultdict(int)
    for edge in edges:
        etype = edge.get("type")
        if etype not in LINK_EDGE_TYPES and etype != "imports":
            continue
        if edge.get("is_resolved") is False:
            continue
        src_unit = fu.unit_of.get(str(edge.get("src")))
        dst_unit = fu.unit_of.get(str(edge.get("dst")))
        if etype == "decorated_by" and src_unit is not None:
            decorators[src_unit] += 1
        if dst_unit is None or src_unit is not None:
            continue
        other = by_id.get(str(edge.get("src"))) or {}
        path = other.get("path")
        if not isinstance(path, str) or path == fu.path:
            continue
        (test_users if is_test_node(path, other.get("meta")) else users)[dst_unit].add(path)

    patches: dict[str, list[str]] = {}
    module = module_name(fu.path) if fu.language == "python" else None
    if module is not None and read_text is not None:
        test_files = sorted({
            str(n["path"]) for n in nodes
            if isinstance(n.get("path"), str) and str(n["path"]).endswith(".py")
            and n["path"] != fu.path and is_test_node(str(n["path"]), n.get("meta"))
        })
        texts = {p: t for p in test_files if (t := read_text(p)) is not None}
        patches = patch_strings(module, (u.name for u in fu.units), texts)

    return {
        u.id: {
            "outside_user_files": len(users[u.id]),
            "outside_test_files": len(test_users[u.id]),
            "patch_string_files": patches.get(u.name, []),
            "decorators": decorators[u.id],
        }
        for u in fu.units
    }


def part_costs(unit_ids: Iterable[str], costs: Mapping[str, Mapping[str, Any]]) -> dict[str, int]:
    """Totals over a part's units (each unit's files counted once per unit)."""
    ids = list(unit_ids)
    return {
        "units_used_outside": sum(1 for u in ids if costs[u]["outside_user_files"]),
        "patch_strings": sum(len(costs[u]["patch_string_files"]) for u in ids),
        "decorated_units": sum(1 for u in ids if costs[u]["decorators"]),
    }
