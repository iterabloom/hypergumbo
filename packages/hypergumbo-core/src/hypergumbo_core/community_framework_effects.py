# SPDX-License-Identifier: AGPL-3.0-or-later
"""What each community framework file in the user's channel keeps reachable.

WHY. A framework file marks functions as entrypoints, and an entrypoint keeps
its whole call tree out of ``dead-code-maybe``. A shipped file is reviewed
before it ships; a file in the user's ``frameworks.d`` that declares
``provenance: community`` usually came from someone else (``hypergumbo social
pull`` installs them so). A wrong or hostile row there could mark real dead
code as live and hide it. The owner's ruling (ADR-0068, 2026-12-20): such a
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

COST. Nothing when the channel holds no community framework file. Otherwise
one entrypoint detection and one walk per file.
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
)
from .ir import Edge, Symbol

__all__ = ["kept_reachable_by_community_files"]


def _covers(match: "dict[str, Any]", concept: "dict[str, Any]") -> bool:
    return all(concept.get(k) == v for k, v in match.items())


def _without_file(
    symbols: "list[Symbol]", file_def: FrameworkPatternDef,
) -> "tuple[list[Symbol], bool]":
    """``symbols`` with the concepts only ``file_def`` produces taken off."""
    merged = load_framework_patterns(file_def.id)
    others = FrameworkPatternDef(
        id=file_def.id, language=file_def.language,
        patterns=[p for p in (merged.patterns if merged else [])
                  if p not in file_def.patterns],
    )
    out: "list[Symbol]" = []
    changed = False
    for sym in symbols:
        concepts = (sym.meta or {}).get("concepts")
        mine = match_patterns(sym, [file_def]) if isinstance(concepts, list) else []
        if not mine or not isinstance(concepts, list):
            out.append(sym)
            continue
        theirs = match_patterns(sym, [others])
        kept = [c for c in concepts
                if not (isinstance(c, dict) and any(_covers(m, c) for m in mine)
                        and not any(_covers(m, c) for m in theirs))]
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
) -> "list[dict[str, Any]]":
    """One entry per community framework file in the user's channel:
    ``{"file", "framework", "kept_reachable"}``, the last the sorted ids of the
    production callables reached only because the file is installed.

    ``detect_seeds`` returns the entrypoint seed ids for a symbol list,
    ``other_seeds`` are the seeds that do not come from entrypoints, and
    ``walk`` is the command's own reachability walk.
    """
    files = community_channel_framework_files()
    if not files:
        return []
    production_ids = set(production)
    report: "list[dict[str, Any]]" = []
    for path, file_def in files:
        reduced, changed = _without_file(symbols, file_def)
        kept: "set[str]" = set()
        if changed:
            without = walk(detect_seeds(reduced, edges) | other_seeds)
            kept = (reachable - without) & production_ids
        report.append({
            "file": Path(path).name,
            "framework": file_def.id,
            "kept_reachable": sorted(kept),
        })
    return report
