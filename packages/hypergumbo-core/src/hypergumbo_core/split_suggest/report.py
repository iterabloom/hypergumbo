# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the ``split_suggest`` payload for one file of a survey.

The payload is returned without its envelope; the CLI wraps it, because the
envelope helper lives in the CLI module and this package must not import it
(the shape ``jank`` uses).

WHAT EVERY PAYLOAD SAYS, whatever it found:

* ``objective``: ``cohesion``, the reader's objective (ADR-0068 ruling 1).
* ``split_unit``: what one part is in the file's language (:mod:`.cycles`).
* every unit once, in exactly one part, with ``placed_by``:
  ``same_file_links``, ``below_floor`` (a group under the floor that links
  to no other part and stays in the file), ``fingerprint`` or ``none``;
* ``verdict``, so a file with nothing to split does not read as a proposal
  (:func:`verdict`), with ``parts_reaching_floor`` and
  ``verdict_at_other_floors``: the same two answers at a third of the floor
  and at three times it (:func:`other_floors`). The grouping does not depend
  on the floor, so it is made once and placed three times;
* ``cut_links``: every same-file link the split turns into an import, and
  in the summary whose they are: the facade's own (``cut_links_from_facade``:
  the facade is the part that imports the others, by design), those that lead
  into the base (``cut_links_into_base``) and the rest, between the other
  parts (``cut_links_between_parts``). Read whole, the count of cut links
  says how tangled the proposal is only where there is no facade and no base;
* ``acyclic`` and ``acyclic_over``: a cycle is reported, never merged, and
  "acyclic" is a statement about the links that were seen;
* ``opened_types``: types opened into their members (:mod:`.units`), so a
  reader knows the proposal changes a type, not only a module; each unit
  that came out of one names it (``member_of``);
* ``dominant_unit``: the one definition that holds most of the lines in
  definitions and was not opened, or null. No part can be smaller than it;
* ``types_apart``: types listed in another part than members of theirs, and
  what that costs in the language (:mod:`.members`);
* ``stand_in_nodes``: how many of the file's nodes mark a site and are no
  definition (:mod:`.units`);
* ``file_lines``, ``lines_in_definitions`` and ``lines_outside_definitions``:
  a proposal covers the definitions the survey records, not the file. Lines
  in no definition (module-level statements, or most of a file whose
  language records few definitions) belong to no part, and the count says
  how much of the file that is. All three are null when the file's text was
  not given;
* ``unresolved_calls`` and ``not_seen``: what the links could not show
  (:mod:`.unseen`), and per unit and part the costs of moving it
  (:mod:`.costs`). None of these weighs in the partition.

The file's own text and the test files' text come in through ``source`` and
``read_text``, so this module reads no file itself; without them the text
checks say they were not made.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Callable, Mapping, Sequence

from ..backend_selection import BACKEND_NAMES
from . import annotation_uses, costs, cycles, graph, members, units, unseen
from .partition import (
    BASE,
    FACADE,
    HUB_PARTS,
    MIN_PART_LINES,
    UNCONNECTED,
    Proposal,
    group,
    part_fingerprint_summary,
    place,
)

SPLIT_SUGGEST_SCHEMA_VERSION = "0.1.0"
VIEW = "split_suggest"
OBJECTIVE = "cohesion"

#: Below this modularity a grouping is called weak. Networks that have groups
#: show about 0.3 to 0.7 (Newman and Girvan, "Finding and evaluating community
#: structure in networks", 2004); under it the best grouping found is little
#: better than what a graph with no groups at all would give.
WEAK_MODULARITY = 0.3


class SplitError(ValueError):
    """The survey cannot answer for the file asked about.

    ``stand_ins`` is how many nodes of the file mark a site and declare
    nothing (:mod:`.units`): a file of route registrations has many of those
    and no definition, and the refusal says so instead of guessing.
    """

    def __init__(self, message: str, stand_ins: int = 0) -> None:
        super().__init__(message)
        self.stand_ins = stand_ins


def verdict(part_lines: Sequence[int], floor: int, modularity: float) -> str:
    """What the proposal amounts to: ``no_split``, ``weak_structure`` or ``split``.

    ``part_lines`` are the lines of the parts that would be modules: the
    ordinary parts, the facade and the base, never ``unconnected``.
    ``no_split``: fewer than two of them reach the floor, so nothing the size
    of a module would leave the file (one group, or groups that all stay).
    ``weak_structure``: two or more do, but the modularity is under
    :data:`WEAK_MODULARITY`, so the parts are a guess. Otherwise ``split``.
    Both thresholds come from outside the proposal: the floor is the caller's
    option and the modularity level is the literature's.
    """
    if sum(1 for n in part_lines if n >= floor) < 2:
        return "no_split"
    return "weak_structure" if modularity < WEAK_MODULARITY else "split"


def reaching_floor(proposal: Proposal, floor: int) -> list[int]:
    """The lines of the parts that would be modules (the ordinary parts, the
    facade and the base, never ``unconnected``) and reach ``floor``."""
    return [p.lines for p in proposal.parts if p.role != UNCONNECTED and p.lines >= floor]


def other_floors(floor: int) -> list[int]:
    """A third of the floor and three times it, to show how much the verdict
    rests on the number the caller chose (owner, 2026-12-23). None at a floor
    of 0, where every group is a part and there is nothing to vary."""
    return [round(floor / 3), floor * 3] if floor > 0 else []


def lines_in_definitions(fu: units.FileUnits, file_lines: int) -> int:
    """How many of the file's lines lie in at least one unit.

    The union of the units' spans, each line counted once (two units can
    share lines), and no line past the file's end (a survey older than the
    file can name one).
    """
    covered = 0
    reached = 0
    for start, end in sorted((u.start_line, min(u.end_line, file_lines)) for u in fu.units):
        start = max(start, reached + 1)
        if end >= start:
            covered += end - start + 1
            reached = end
    return covered


def survey_facts(behavior_map: Mapping[str, Any]) -> dict[str, Any]:
    """What the survey says of itself: when it was made, by which version, and
    which backends ran beside the tree-sitter analyzers.

    The backend set changes the proposal (on 52 files of this repository the
    default backends and tree-sitter alone gave the same grouping in 14: the
    second holds a median 78% of the first's same-file links), so the report
    names it. ``backends`` is None when the survey lists no runs: not known,
    which is not "none ran".
    """
    runs = behavior_map.get("analysis_runs")
    limits = behavior_map.get("limits")
    made = behavior_map.get("generated_at")
    version = limits.get("analyzer_version") if isinstance(limits, Mapping) else None
    return {
        "generated_at": made if isinstance(made, str) else None,
        "analyzer_version": version if isinstance(version, str) else None,
        "backends": sorted({str(r.get("pass")) for r in runs if isinstance(r, Mapping)
                            and r.get("pass") in BACKEND_NAMES})
        if isinstance(runs, list) else None,
    }


def parse_state(behavior_map: Mapping[str, Any], path: str) -> dict[str, Any] | None:
    """Whether the survey read ``path`` whole: ``limits.failed_files`` lists a
    file it read in part (tree-sitter's error recovery), with the reason.

    None when the survey carries no such list: not known. A partly read file
    still gets its proposal (13 of one C repository's 16 files are such), and
    the damage is not graded (its size did not tell good from bad, WI-vufur):
    the report says the one thing the reader cannot see, that definitions may
    be missing. On one C++ file of the third trial the three largest
    functions (677 lines) were in no unit and the report read "40% outside
    every definition" and "Cycles: None".
    """
    limits = behavior_map.get("limits")
    failed = limits.get("failed_files") if isinstance(limits, Mapping) else None
    if not isinstance(failed, list):
        return None
    for entry in failed:
        if isinstance(entry, Mapping) and entry.get("path") == path:
            return {"complete": False, "reason": str(entry.get("reason") or "")}
    return {"complete": True, "reason": None}


def _binds(noted: annotation_uses.Annotations) -> Callable[[int, str], str | None]:
    def annotated(line: int, name: str) -> str | None:
        use = noted.only(line, name)
        if use is None:
            return None
        return "annotation" if use.when == annotation_uses.NEVER else use.when
    return annotated


def build(
    behavior_map: Mapping[str, Any], path: str, min_part_lines: int = MIN_PART_LINES,
    source: str | None = None, read_text: costs.ReadText | None = None,
) -> dict[str, Any]:
    """The payload for ``path`` (repository-relative, as the survey writes it)."""
    nodes: Sequence[Mapping[str, Any]] = behavior_map.get("nodes") or []
    edges: Sequence[Mapping[str, Any]] = behavior_map.get("edges") or []
    fu = units.file_units(nodes, path)
    if not fu.units:
        raise SplitError(
            f"the survey holds no definitions with a line span in {path!r}", fu.stand_ins)
    noted = annotation_uses.read(source) if fu.language == "python" else None
    fg = graph.build(nodes, edges, fu, None if noted is None else _binds(noted))
    grouping = group(fg, frozenset(u.id for u in fu.units if u.opened))
    elsewhere = []
    held = members.held(edges, fu)
    for floor in other_floors(min_part_lines):
        reached = reaching_floor(place(fu, fg, grouping, floor, held), floor)
        elsewhere.append({
            "min_part_lines": floor,
            "verdict": verdict(reached, floor, grouping.modularity),
            "parts_reaching_floor": len(reached),
        })
    proposal = place(fu, fg, grouping, min_part_lines, held)
    cut = cycles.cut_links(fg.links, proposal.part_of)
    lines_of = {p.id: p.lines for p in proposal.parts}
    found = cycles.find(cut, proposal.part_of, fu.language, lines_of, fu.owner_of)
    role_of = {p.id: p.role for p in proposal.parts}
    from_facade = sum(1 for link in cut if role_of[proposal.part_of[link.src_unit]] == FACADE)
    into_base = sum(1 for link in cut if role_of[proposal.part_of[link.dst_unit]] == BASE
                    and role_of[proposal.part_of[link.src_unit]] != FACADE)
    apart = members.apart(held, fu, proposal.part_of)
    unlinked = (None if noted is None else
                annotation_uses.without_link(noted, fu, fg.links, proposal.part_of))
    parsed = parse_state(behavior_map, path)
    by_unit = {u.id: u for u in fu.units}
    dominant = by_unit.get(fu.dominant or "")
    unit_lines = sum(u.lines for u in fu.units)
    calls = unseen.unresolved_calls(nodes, edges, fu, proposal.part_of)
    not_seen = unseen.mentioned_without_link(fu, fg.links, source)
    unit_costs = costs.unit_costs(nodes, edges, fu, read_text)

    imports_from: dict[str, set[str]] = defaultdict(set)
    for link in cut:
        imports_from[proposal.part_of[link.src_unit]].add(proposal.part_of[link.dst_unit])
    imported_by: dict[str, set[str]] = defaultdict(set)
    for src, dsts in imports_from.items():
        for dst in dsts:
            imported_by[dst].add(src)

    parts = []
    for part in proposal.parts:
        parts.append({
            "id": part.id, "role": part.role, "name_hint": part.name_hint,
            "lines": part.lines, "unit_count": len(part.units),
            **part_fingerprint_summary(part, fg),
            "imports_from": sorted(imports_from.get(part.id, set())),
            "imported_by": sorted(imported_by.get(part.id, set())),
            "move_costs": costs.part_costs((u.id for u in part.units), unit_costs),
            "units": [{**u.as_dict(), "placed_by": proposal.placed_by[u.id],
                       "member_of": (fu.owner_of.get(u.id)
                                     if fu.owner_of.get(u.id) != u.id else None),
                       "costs": unit_costs[u.id]} for u in part.units],
        })
    file_lines = len(source.splitlines()) if source is not None else None
    in_definitions = lines_in_definitions(fu, file_lines) if file_lines is not None else None
    placed: defaultdict[str, int] = defaultdict(int)
    for how in proposal.placed_by.values():
        placed[how] += 1
    modules = reaching_floor(proposal, min_part_lines)
    return {
        "file": path,
        "language": fu.language,
        "objective": OBJECTIVE,
        "split_unit": cycles.split_unit(fu.language),
        "survey": survey_facts(behavior_map),
        "parse": parsed,
        "settings": {
            "min_part_lines": min_part_lines, "hub_parts": HUB_PARTS,
            "dominant_share": units.DOMINANT_SHARE,
        },
        "summary": {
            "units": len(fu.units),
            "unit_lines": unit_lines,
            "file_lines": file_lines,
            "lines_in_definitions": in_definitions,
            "lines_outside_definitions": (
                file_lines - in_definitions
                if file_lines is not None and in_definitions is not None else None),
            "parts": len(proposal.parts),
            "verdict": verdict(modules, min_part_lines, proposal.modularity),
            "parts_reaching_floor": len(modules),
            "verdict_at_other_floors": elsewhere,
            "louvain_parts": proposal.louvain_parts,
            "modularity": round(proposal.modularity, 4),
            "same_file_links": len(fg.links),
            "cut_links": len(cut),
            "cut_links_from_facade": from_facade,
            "cut_links_into_base": into_base,
            "cut_links_between_parts": len(cut) - from_facade - into_base,
            "cycles": len(found),
            "acyclic": not found,
            "acyclic_over": "resolved_same_file_links",
            "placed_by_same_file_links": placed["same_file_links"],
            "placed_by_below_floor": placed["below_floor"],
            "placed_by_fingerprint": placed["fingerprint"],
            "placed_by_members": placed["members"],
            "placed_by_none": placed["none"],
            "placed_by_opened_type": placed["opened_type"],
            "nodes_without_span": fu.no_span,
            "stand_in_nodes": fu.stand_ins,
            "types_apart_from_members": len(apart),
            "unresolved_calls": calls["unresolved_calls"],
            "unresolved_naming_a_definition_here": calls["naming_a_definition_here"],
            "unresolved_may_cross": calls["may_cross"],
            "unresolved_tied_elsewhere": calls["tied_elsewhere_by_the_survey"],
            "mentioned_without_link": len(not_seen["units"]) if not_seen["checked"] else None,
            "partly_parsed": None if parsed is None else not parsed["complete"],
            "annotations_at_load_crossing_without_link": (
                None if unlinked is None else sum(1 for u in unlinked if u["crosses"])),
        },
        "opened_types": fu.opened_types,
        "dominant_unit": None if dominant is None else {
            "id": dominant.id, "name": dominant.name, "kind": dominant.kind,
            "lines": dominant.lines, "share": round(dominant.lines / unit_lines, 4),
        },
        "types_apart": {"cost": members.cost(cycles.split_unit(fu.language)), "types": apart},
        "annotations": (None if noted is None or unlinked is None else
                        {"deferred": noted.deferred, "read_at_load_without_link": unlinked}),
        "parts": parts,
        "cut_links": [link.as_dict() for link in cut],
        "cycles": found,
        "unresolved_calls": calls,
        "not_seen": not_seen,
    }
