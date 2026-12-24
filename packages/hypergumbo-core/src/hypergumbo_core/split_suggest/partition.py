# SPDX-License-Identifier: AGPL-3.0-or-later
"""Propose parts for one file: Louvain, then hubs, orphans and small parts.

THE STEPS, in order.

1. LOUVAIN over the units that have at least one same-file link
   (:mod:`.louvain`), weights = how many links join two units.
2. HUBS. A unit that uses units in :data:`HUB_PARTS` or more other parts (a
   parser builder that names every command) would pull every part into one;
   it goes to the FACADE, the module left at the file's old path, with every
   unit that uses it, so no part has to import the facade. A unit used by
   :data:`HUB_PARTS` or more other parts (the shared loader every command
   calls) goes to the BASE module, with every unit it uses, so the base
   imports no part. Hubs are only looked for when Louvain found at least
   :data:`HUB_PARTS` parts. A unit that is both goes to the base; if that
   leaves the base and the facade in a cycle, :mod:`.cycles` says so.
2a. AN OPENED TYPE STAYS. When a type was opened into its members
   (:mod:`.units`), the facade is that type: its own unit (its declaration,
   its constructors) is in the facade whatever its links say, never in the
   base, marked ``placed_by: opened_type``, and every unit that uses it comes
   with it, as for a hub. Measured on the 2,673 files of the third trial that
   have an opened type: with the own unit moved alone, 1,824 constructors
   were left in another part; with constructors joined to it and no more,
   every method that builds the type imported the facade (cycles 8 to 27);
   with the units that use it, cut links stayed level (2,623 to 2,606), cycles
   went 8 to 11, and 17 verdicts changed.
3. SMALL PARTS. A part with fewer than ``min_part_lines`` lines merges into
   the part it has the most links with (ties: the earlier part), smallest
   first, until none is left or none can merge. The facade and the base never
   merge: they are roles, not features.
3a. BELOW THE FLOOR WITH NOWHERE TO MERGE. A group still under the floor has
   no link to any other part (it would have merged): its links, if any, go to
   the facade or the base. It stays in the file, which is what the facade is,
   marked ``placed_by: below_floor``. Proposing it as a module of its own
   gave lists of two-line modules (a setter and its wrapper), and staying
   cuts nothing new: nothing outside the facade uses it. With a floor of 0
   every group is a part.
4. ORPHANS. A unit with no same-file link is placed after the small parts
   merge and the groups below the floor leave, so a lone orphan never keeps a
   part alive. An orphan that holds no unit is placed by its outside
   fingerprint (:mod:`.graph`): into the part whose linked units'
   fingerprints share the most with it (Jaccard over the union; ties: the
   earlier part), marked ``placed_by: fingerprint``. With nothing shared it
   goes to the ``unconnected`` part, marked ``placed_by: none``. A TYPE
   whose members are units of their own (Rust, Go: a method is written
   outside its type's lines, :mod:`.members`) is asked after those, when
   its members are where they will be, and after a type it holds: it goes
   where most of its placed members are (ties: the earlier part, then the
   facade, then the base), marked ``placed_by: members``. The struct
   belongs with its methods before it belongs with the outside files that
   name it, and this reads no link and moves no linked unit, so the one
   objective stands. Only a type none of whose members was placed goes by
   its own fingerprint.

Parts are numbered by their first unit's line; each is named after its
largest unit, a hint for the reader, not a proposal of a module name.

TWO FUNCTIONS. Steps 1 and 2 do not depend on the floor (:func:`group`);
steps 3 to 4 do (:func:`place`). The report places one grouping at the floor
the caller gave and at two others, to say how much its verdict rests on that
number.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Mapping

from . import louvain
from .graph import FileGraph, jaccard, pair
from .units import FileUnits, Unit

#: A unit touching this many other parts is a hub.
HUB_PARTS = 3

#: Default floor below which a part merges into its best neighbour.
MIN_PART_LINES = 200

FACADE = "facade"
BASE = "base"
UNCONNECTED = "unconnected"


@dataclass
class Part:
    """One proposed module."""

    id: str  # axis: identity
    role: str  # axis: bounded-enum — "part", "facade", "base", "unconnected"
    units: list[Unit] = field(default_factory=list)

    @property
    def lines(self) -> int:
        """Lines of the units it holds."""
        return sum(u.lines for u in self.units)

    @property
    def name_hint(self) -> str:
        """The largest unit's name (the earliest on a tie)."""
        if not self.units:
            return ""
        return max(self.units, key=lambda u: (u.lines, -u.start_line)).name


@dataclass
class Proposal:
    """Where every unit of the file goes, and why."""

    parts: list[Part]
    part_of: dict[str, str]
    placed_by: dict[str, str]
    modularity: float
    louvain_parts: int


def _directed(graph: FileGraph) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    uses: dict[str, set[str]] = defaultdict(set)
    used_by: dict[str, set[str]] = defaultdict(set)
    for link in graph.links:
        uses[link.src_unit].add(link.dst_unit)
        used_by[link.dst_unit].add(link.src_unit)
    return uses, used_by


def _closure(start: set[str], step: Mapping[str, set[str]], exclude: set[str]) -> set[str]:
    seen = set(start)
    todo = sorted(start)
    while todo:
        for nxt in sorted(step.get(todo.pop(), set())):
            if nxt not in seen and nxt not in exclude:
                seen.add(nxt)
                todo.append(nxt)
    return seen


def _hubs(
    group: dict[str, int], uses: Mapping[str, set[str]], used_by: Mapping[str, set[str]],
    stays: frozenset[str] = frozenset(),
) -> tuple[set[str], set[str]]:
    """(base, facade) unit sets, closures included (module docstring, steps 2 and 2a)."""
    in_hubs: set[str] = set()
    out_hubs: set[str] = set()
    if len(set(group.values())) >= HUB_PARTS:
        in_hubs = {u for u in group if u not in stays and len(
            {group[s] for s in used_by.get(u, set()) if group[s] != group[u]}) >= HUB_PARTS}
        out_hubs = {u for u in group if len(
            {group[d] for d in uses.get(u, set()) if group[d] != group[u]}) >= HUB_PARTS}
    base = _closure(in_hubs, uses, set(stays))
    facade = _closure((out_hubs | stays) - base, used_by, base)
    return base, facade


def _merge_small(groups: dict[int, set[str]], graph: FileGraph, lines: Mapping[str, int],
                 min_part_lines: int) -> dict[int, set[str]]:
    def size(g: int) -> int:
        return sum(lines[u] for u in groups[g])

    while True:
        small = sorted((g for g in groups if size(g) < min_part_lines), key=lambda g: (size(g), g))
        merged = False
        for g in small:
            ties: dict[int, float] = defaultdict(float)
            for other, members in groups.items():
                if other == g:
                    continue
                for a in groups[g]:
                    for b in members:
                        ties[other] += graph.weights.get(pair(a, b), 0.0)
            best = sorted((g2 for g2, w in ties.items() if w > 0), key=lambda g2: (-ties[g2], g2))
            if best:
                groups[best[0]] |= groups.pop(g)
                merged = True
                break
        if not merged:
            return groups


@dataclass(frozen=True)
class Grouping:
    """Steps 1 and 2: what the links alone say, before any floor is applied.

    Nothing here depends on ``min_part_lines``, so one grouping answers for
    every floor: :func:`place` applies steps 3 to 4 to a copy of it, and the
    report asks it for the floor the caller gave and for two others.
    """

    linked: tuple[str, ...]
    groups: Mapping[int, frozenset[str]]
    base: frozenset[str]
    facade: frozenset[str]
    #: The opened types' own units: in ``facade``, linked or not.
    stays: frozenset[str]
    modularity: float
    louvain_parts: int


def group(graph: FileGraph, stays: frozenset[str] = frozenset()) -> Grouping:
    """Louvain over the linked units, then the hubs (module docstring, steps 1-2a).

    ``stays``: the opened types' own units.
    """
    linked = sorted({link.src_unit for link in graph.links} | {link.dst_unit for link in graph.links})
    community = louvain.partition(linked, graph.weights)
    uses, used_by = _directed(graph)
    base, facade = _hubs(community, uses, used_by, stays)
    groups: dict[int, set[str]] = defaultdict(set)
    for unit, c in community.items():
        if unit not in base and unit not in facade:
            groups[c].add(unit)
    return Grouping(
        linked=tuple(linked),
        groups={c: frozenset(members) for c, members in groups.items()},
        base=frozenset(base), facade=frozenset(facade), stays=stays,
        modularity=louvain.modularity(graph.weights, community),
        louvain_parts=len(set(community.values())),
    )


def place(
    fu: FileUnits, graph: FileGraph, grouping: Grouping, min_part_lines: int = MIN_PART_LINES,
    held: Mapping[str, set[str]] | None = None,
) -> Proposal:
    """Steps 3 to 4 at one floor, on a copy of ``grouping`` (which is left as it was).

    ``held``: per type, the units that are its members (:func:`.members.held`).
    """
    linked = grouping.linked
    base, facade = set(grouping.base), set(grouping.facade)
    lines = {u.id: u.lines for u in fu.units}
    groups = _merge_small(
        {c: set(members) for c, members in grouping.groups.items()},
        graph, lines, min_part_lines)

    by_id = {u.id: u for u in fu.units}
    placed_by = dict.fromkeys(linked, "same_file_links")
    placed_by.update(dict.fromkeys(grouping.stays, "opened_type"))
    for g in sorted(g for g, members in groups.items()
                    if sum(lines[u] for u in members) < min_part_lines):
        staying = groups.pop(g)
        facade |= staying
        placed_by.update(dict.fromkeys(staying, "below_floor"))
    def first_line(units: set[str]) -> int:
        return min(by_id[u].start_line for u in units)

    homes: list[tuple[tuple[int, int, int], set[str]]] = [
        ((0, first_line(m), g), m) for g, m in groups.items()]
    homes += [((1, 0, 0), facade), ((2, 0, 0), base)]
    fingerprint_of = {g: frozenset().union(*(graph.fingerprints.get(u, frozenset()) for u in m))
                      for g, m in groups.items()}
    unconnected: set[str] = set()

    def by_outside_files(unit: str) -> None:
        own = graph.fingerprints.get(unit, frozenset())
        scored = sorted(((jaccard(own, fingerprint_of[g]), g) for g in groups), key=lambda t: (-t[0], t[1]))
        if scored and scored[0][0] > 0:
            groups[scored[0][1]].add(unit)
            placed_by[unit] = "fingerprint"
        else:
            unconnected.add(unit)
            placed_by[unit] = "none"

    members_of = held or {}
    orphans = sorted(u.id for u in fu.units if u.id not in placed_by)
    for unit in orphans:
        if not members_of.get(unit):
            by_outside_files(unit)
    # A type is asked once its members are where they will be, and again
    # after a type it holds has been placed.
    waiting = [unit for unit in orphans if members_of.get(unit)]
    while waiting:
        still: list[str] = []
        for unit in waiting:
            most = sorted(((-len(m & members_of[unit]), rank) for rank, m in homes))[0]
            if most[0] < 0:
                next(m for rank, m in homes if rank == most[1]).add(unit)
                placed_by[unit] = "members"
            else:
                still.append(unit)
        if len(still) == len(waiting):
            break
        waiting = still
    for unit in waiting:
        by_outside_files(unit)

    parts: list[Part] = []
    for n, g in enumerate(sorted(groups, key=lambda g: (first_line(groups[g]), g)), start=1):
        parts.append(Part(f"part-{n}", "part", _ordered(groups[g], by_id)))
    for role, members in ((FACADE, facade), (BASE, base), (UNCONNECTED, unconnected)):
        if members:
            parts.append(Part(role, role, _ordered(members, by_id)))
    part_of = {u.id: p.id for p in parts for u in p.units}
    return Proposal(parts=parts, part_of=part_of, placed_by=placed_by,
                    modularity=grouping.modularity, louvain_parts=grouping.louvain_parts)


def _ordered(ids: set[str], by_id: Mapping[str, Unit]) -> list[Unit]:
    return sorted((by_id[i] for i in ids), key=lambda u: (u.start_line, u.id))


def part_fingerprint_summary(part: Part, graph: FileGraph) -> dict[str, Any]:
    """Per part: how many outside files use it and how many it uses (a column, never a weight)."""
    users: set[str] = set()
    callees: set[str] = set()
    for unit in part.units:
        for tag in graph.fingerprints.get(unit.id, frozenset()):
            (users if tag.startswith("u:") else callees).add(tag[2:])
    return {"outside_user_files": len(users), "outside_used_files": len(callees)}
