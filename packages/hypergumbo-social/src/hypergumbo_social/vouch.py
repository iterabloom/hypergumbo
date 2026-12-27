# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vouching for an installed file, by command.

WHAT VOUCHING IS. ``pull`` installs every file as ``provenance: community``:
its rows only add, never displace a row hypergumbo ships or the reader wrote,
and never make a verdict cleaner. A reader who has read a file and trusts it
vouches for it, and its rows then count as the reader's own. Before this
module that was done by opening the file and deleting a line. ``social
vouch`` does it for them: it shows the rows, asks once, and rewrites the line
to ``provenance: vouched``.

A DELETED LINE COUNTS TOO. Core's loaders treat any file that does not say
``community`` as the reader's own, so a pulled file whose line the reader
deleted in an editor is trusted like one vouched for by command, and the
commands here say so: ``social vouched`` lists it as vouched and ``social
unvouch`` writes the line back. What tells such a file from one the reader
wrote is its name, which a pull gave it. The frameworks loader goes by the
same two signs: the reader's own file for a framework hypergumbo ships
REPLACES the shipped definition whole, and nobody who vouches for one pulled
row means to throw the rest away, so core ADDS a pulled frameworks file to
the definition, vouched for by either way
(``framework_patterns._read_framework_patterns``). The command writes a value
and deletes nothing so that the file keeps saying, to a person who opens it,
that it came from someone else.

ROWS. ``--rows`` vouches for some rows of a file and leaves the rest
community. The picked rows go into a second file beside the original, named
with :data:`pull.ROWS_SUFFIX`, which ``pull`` treats as part of the original:
it stays while the original stays and goes when the original goes, so an
author's withdrawal reaches rows a reader picked out. A row is one item of a
top-level list or one entry of a top-level mapping; the fields that describe
the file as a whole (:data:`WHOLE_FILE_KEYS`, and every top-level scalar) are
copied to the second file unchanged. What comes out is checked by the same
validator ``pull`` uses before anything is written.

LOCKS. ``--lock`` also records the file in ``locked.toml``. A locked file
stays when its author withdraws it (``pull.py``, RETRACTIONS). Nothing is
locked unless the reader asks.

IDS. A file is named by the first eight hex digits of its assertion's hash,
which are in its file name. Any prefix that names exactly one installed file
is accepted.

ONLY AT A TERMINAL. Vouching turns text someone else wrote into rows that can
change a verdict, so it is a person's decision: the command refuses when no
person is at both ends, and has no flag that answers for them. What it prints
of the file is made printable first (:func:`printable`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import AbstractSet, Any, Dict, List, Optional, Sequence, Tuple

import yaml

from .families import accepted_families, stamp_community, validate_overlay
from .pull import PREFIX, ROWS_SUFFIX, channel

__all__ = [
    "VOUCHED",
    "WHOLE_FILE_KEYS",
    "Installed",
    "find",
    "installed",
    "parse_picks",
    "printable",
    "rows_of",
    "rows_text",
    "shown_rows",
    "vouched_text",
]

#: The provenance value a vouched file carries (core's ``PROVENANCE_VOUCHED``).
VOUCHED = "vouched"

#: Top-level keys that describe a family's file as a whole and are not rows.
#: Every top-level scalar is treated the same way without being listed.
WHOLE_FILE_KEYS: Dict[str, frozenset[str]] = {
    "frameworks": frozenset({"evidence", "imports", "package"}),
}

_NAME_RE = re.compile(
    rf"\A{re.escape(PREFIX)}(?P<author>[0-9a-f]{{8}})--(?P<hash>[0-9a-f]{{8}})\.yaml\Z")
_REF_RE = re.compile(r"\A[0-9a-f]{1,64}\Z")

_VOUCHED_HEADER = (
    "# Installed by `hypergumbo social pull`, and vouched for with\n"
    "# `hypergumbo social vouch`. `hypergumbo social unvouch` undoes that.\n")
_ROWS_HEADER = (
    "# Rows picked with `hypergumbo social vouch --rows` out of the file of the\n"
    "# same name without `--rows`. It goes when that file goes.\n")


@dataclass(frozen=True)
class Installed:
    """One file ``pull`` installed, and what the reader has done with it."""

    path: Path
    family: str
    author8: str
    ident: str  # the first eight hex digits of the assertion's hash
    vouched: bool  # the whole file
    rows: Optional[Path]  # the file of picked rows, when there is one
    locked: bool

    @property
    def trusted(self) -> bool:
        """Whether the reader vouched for any of it."""
        return self.vouched or self.rows is not None


def _mapping(text: str) -> Dict[str, Any]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _whole_file_vouched(text: str) -> bool:
    """Whether an installed file's text says the reader vouched for all of it."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return False
    if not isinstance(data, dict):
        return False
    return "provenance" not in data or data["provenance"] == VOUCHED


def installed(home: Path, locked: AbstractSet[str] = frozenset()) -> List[Installed]:
    """Every file ``pull`` installed under ``home``, in family then name order.
    A file is vouched for when it says ``vouched`` or has no provenance line
    (the reader deleted it). One that says ``community`` or anything else, or
    does not parse as a mapping, is not."""
    found: List[Installed] = []
    for family in accepted_families():
        directory = home / str(channel(family))
        for path in sorted(directory.glob(f"{PREFIX}*.yaml")):
            named = _NAME_RE.match(path.name)
            if named is None:  # a file of picked rows, or a stranger's file
                continue
            rows = path.with_name(f"{path.stem}{ROWS_SUFFIX}.yaml")
            found.append(Installed(
                path, family, named["author"], named["hash"],
                _whole_file_vouched(path.read_text(encoding="utf-8")),
                rows if rows.is_file() else None, path.name in locked))
    return found


def find(files: Sequence[Installed], ref: str) -> Installed:
    """The installed file ``ref`` names: any prefix of its id (hex), or more of
    the assertion's hash than the eight digits the id holds. Raises ValueError
    when ``ref`` is malformed, names nothing, or names several files."""
    ref = ref.strip().lower()
    if not _REF_RE.match(ref):
        raise ValueError(f"{ref!r} is not an id (hex digits, as `social vouched` and "
                         "`social vouch` list them)")
    matches = [f for f in files if f.ident.startswith(ref[:8]) and
               (len(ref) <= 8 or f.ident == ref[:8])]
    if not matches:
        raise ValueError(f"no installed file has an id starting with {ref[:8]}")
    if len(matches) > 1:
        ids = ", ".join(sorted(f.ident for f in matches))
        raise ValueError(f"{ref} names {len(matches)} installed files ({ids}); "
                         "give more of the id")
    return matches[0]


def printable(text: str, limit: int = 200) -> str:
    """``text`` as one line a terminal can show safely: control characters
    become spaces, and a long line is cut."""
    line = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())
    return line if len(line) <= limit else line[:limit - 3] + "..."


Row = Tuple[str, Any, Any]  # (section, index or key, value)


def rows_of(family: str, text: str) -> List[Row]:
    """The rows of an installed file, in file order: each item of a top-level
    list and each entry of a top-level mapping, outside the family's
    whole-file keys."""
    whole = WHOLE_FILE_KEYS.get(family, frozenset())
    rows: List[Row] = []
    for section, value in _mapping(text).items():
        if section in whole:
            continue
        if isinstance(value, list):
            rows.extend((section, index, item) for index, item in enumerate(value))
        elif isinstance(value, dict):
            rows.extend((section, key, item) for key, item in value.items())
    return rows


def shown_rows(family: str, text: str) -> List[str]:
    """One printable line per row, for the reader to read before they answer."""
    lines = []
    for section, key, value in rows_of(family, text):
        body = value if isinstance(key, int) else {key: value}
        flat = yaml.safe_dump(body, default_flow_style=True, sort_keys=False,
                              allow_unicode=True, width=10_000)
        lines.append(printable(f"{section}: {flat}"))
    return lines


def parse_picks(answer: str, count: int) -> List[int]:
    """The row numbers ``answer`` names, from 1 to ``count``, in order and each
    once: ``1,3-5``, or ``all``. Raises ValueError for anything else; an empty
    answer picks nothing."""
    answer = answer.strip().lower()
    if answer == "all":
        return list(range(1, count + 1))
    picked: List[int] = []
    for part in (p.strip() for p in answer.split(",") if p.strip()):
        low, dash, high = part.partition("-")
        if not low.isdigit() or (dash and not high.isdigit()):
            raise ValueError(f"{part!r} is not a row number or a range such as 3-5")
        first, last = int(low), int(high) if dash else int(low)
        if not 1 <= first <= last <= count:
            raise ValueError(f"{part!r} is outside rows 1 to {count}")
        picked.extend(n for n in range(first, last + 1) if n not in picked)
    return sorted(picked)


def vouched_text(text: str) -> str:
    """An installed file's text with ``provenance: vouched`` in place of
    ``community``. Raises ``families.OverlayError`` for a file that is not
    a mapping."""
    stamp_community(text)  # raises for a file that is not a mapping
    data: Dict[str, Any] = {"provenance": VOUCHED}
    data.update((k, v) for k, v in _mapping(text).items() if k != "provenance")
    return _VOUCHED_HEADER + str(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def rows_text(family: str, text: str, picks: Sequence[int]) -> str:
    """The file of picked rows: the whole-file fields and scalars of ``text``,
    its rows numbered ``picks`` (1-based, as :func:`shown_rows` lists them),
    and ``provenance: vouched``. Raises ``families.OverlayError`` when the
    result is not a file the family's loader accepts, and ValueError for no
    pick."""
    if not picks:
        raise ValueError("no row was picked")
    rows = rows_of(family, text)
    wanted = {(rows[n - 1][0], rows[n - 1][1]) for n in picks}
    whole = WHOLE_FILE_KEYS.get(family, frozenset())
    out: Dict[str, Any] = {}
    for section, value in _mapping(text).items():
        if section == "provenance":
            continue
        if section in whole or not isinstance(value, (list, dict)):
            out[section] = value
        elif isinstance(value, list):
            kept = [item for index, item in enumerate(value) if (section, index) in wanted]
            if kept:
                out[section] = kept
        else:
            kept_map = {key: item for key, item in value.items() if (section, key) in wanted}
            if kept_map:
                out[section] = kept_map
    body = str(yaml.safe_dump(out, sort_keys=False, allow_unicode=True))
    # Checked as the rows alone, the way ``pull`` checked the file they come
    # from; the provenance line is this module's and is added after.
    validate_overlay(family, body)
    return f"{_ROWS_HEADER}provenance: {VOUCHED}\n{body}"
