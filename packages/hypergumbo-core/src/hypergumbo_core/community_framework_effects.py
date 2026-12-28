# SPDX-License-Identifier: AGPL-3.0-or-later
"""What each community framework file in the user's channel keeps reachable.

WHY. A framework file marks functions as entrypoints, and an entrypoint keeps
its whole call tree out of ``dead-code-maybe``. A shipped file is reviewed
before it ships; a file in the user's ``frameworks.d`` that declares
``provenance: community`` usually came from someone else (``hypergumbo social
pull`` installs them so). A wrong or hostile row there could mark real dead
code as live and hide it. The owner's ruling (ADR-0069, 2026-12-20): such a
file takes effect, and ``dead-code-maybe`` lists, per file, the callables that
would be unreached without it, so a bad row is easy to see and undo. This is
ADR-0061's "disclosed, not withheld" for frameworks, made concrete for the one
command where those rows remove findings.

HOW. For each such file, the run is repeated without it, on the walk's own
inputs and nothing else. A symbol loses a concept the file's own patterns
produce, unless another pattern loaded for the same framework id (shipped, the
user's own, or another community file) produces the same concept on it.
Entrypoints are detected again on the reduced symbols, the seed set is rebuilt
the way the command builds it, and the walk is run again. The callables the
first walk reached and this one does not are the ones the file keeps alive.

LIMIT. Only definition-based patterns (decorators, bases, annotations, names)
are taken back. A file's ``usage:`` rows act through recorded call sites in a
later phase and are not attributed here; their effect is not listed.

TOGETHER. Two files that mark the same callable each keep nothing on their
own, since removing either leaves the other's row. So the run is also
repeated without all of them at once, and the callables only that run loses
are listed as kept reachable by the community files together. Owner ruling,
2026-12-20: two bad files must not be able to hide dead code between them.

COST. Nothing when the channel holds no community framework file. Otherwise
at most one entrypoint detection and one walk per file, and one more of each
for all of them; a run that takes no concept off any symbol skips both.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable, Iterable

from .framework_patterns import (
    FrameworkPatternDef,
    community_channel_framework_files,
    load_framework_patterns,
    match_patterns,
    own_framework_id,
)
from .ir import Edge, Symbol

__all__ = ["kept_reachable_by_community_files"]


def _covers(match: "dict[str, Any]", concept: "dict[str, Any]") -> bool:
    return all(concept.get(k) == v for k, v in match.items())


def _without_files(
    symbols: "list[Symbol]", file_defs: "list[FrameworkPatternDef]",
) -> "tuple[list[Symbol], bool]":
    """``symbols`` with the concepts only ``file_defs`` produce taken off.

    A concept stays when a pattern loaded for the same framework id that is
    not one of ``file_defs`` (shipped, the user's own, or another community
    file) produces it too.
    """
    others: "list[FrameworkPatternDef]" = []
    for fid in sorted({d.id for d in file_defs}):
        merged = load_framework_patterns(fid)
        theirs = [d for d in file_defs if d.id == fid]
        others.append(FrameworkPatternDef(
            id=fid, language=theirs[0].language,
            patterns=[p for p in (merged.patterns if merged else [])
                      if not any(p in d.patterns for d in theirs)],
        ))
    out: "list[Symbol]" = []
    changed = False
    for sym in symbols:
        concepts = (sym.meta or {}).get("concepts")
        mine = match_patterns(sym, file_defs) if isinstance(concepts, list) else []
        if not mine or not isinstance(concepts, list):
            out.append(sym)
            continue
        kept_by_others = match_patterns(sym, others)
        kept = [c for c in concepts
                if not (isinstance(c, dict) and any(_covers(m, c) for m in mine)
                        and not any(_covers(m, c) for m in kept_by_others))]
        if len(kept) == len(concepts):
            out.append(sym)
            continue
        reduced = copy.copy(sym)
        reduced.meta = {**(sym.meta or {}), "concepts": kept}
        out.append(reduced)
        changed = True
    return out, changed


def kept_reachable_by_community_files(
    symbols: "list[Symbol]",
    edges: "list[Edge]",
    *,
    detect_seeds: "Callable[[list[Symbol], list[Edge]], set[str]]",
    other_seeds: "set[str]",
    walk: "Callable[[set[str]], set[str]]",
    reachable: "set[str]",
    production: "Iterable[str]",
) -> "tuple[list[dict[str, Any]], list[str]]":
    """What the community framework files in the user's channel keep reachable.

    Returns ``(per_file, together)``. ``per_file`` has one entry per file,
    ``{"file", "framework", "kept_reachable"}``: the production callables
    reached only because that one file is installed. ``framework`` is the
    file's id when that is one of hypergumbo's own (a shipped framework, an
    alias, a convention file) and ``None`` otherwise: the id of a file for a
    framework hypergumbo does not ship is a word its author chose, and a
    file someone else wrote does not get to put a word into a report. The
    file's name says which file it is. ``together`` is the
    production callables reached only because the community files as a whole
    are installed. It is the list that cannot be emptied by two files marking
    the same callable, which each file's own list misses because removing
    either one alone changes nothing.

    ``detect_seeds`` returns the entrypoint seed ids for a symbol list,
    ``other_seeds`` are the seeds that do not come from entrypoints, and
    ``walk`` is the command's own reachability walk.
    """
    files = community_channel_framework_files()
    if not files:
        return [], []
    production_ids = set(production)

    def _kept(defs: "list[FrameworkPatternDef]") -> "list[str]":
        reduced, changed = _without_files(symbols, defs)
        if not changed:
            return []
        without = walk(detect_seeds(reduced, edges) | other_seeds)
        return sorted((reachable - without) & production_ids)

    per_file = [
        {"file": Path(path).name,
         "framework": file_def.id if own_framework_id(file_def.id) else None,
         "kept_reachable": _kept([file_def])}
        for path, file_def in files
    ]
    together = _kept([d for _, d in files])
    return per_file, together
