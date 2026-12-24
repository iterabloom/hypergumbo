# SPDX-License-Identifier: AGPL-3.0-or-later
"""Types that a proposal lists apart from their own members, and what that costs.

WHERE IT HAPPENS. A unit is a node no other node's lines hold (:mod:`.units`).
In Python, Java, TypeScript, C# and PHP a method is written inside its
class's lines, so it rolls up into the class and moves with it. In Rust an
``impl`` block, and in Go a method declaration, is written outside the type's
own lines: each method is a unit of its own, tied to its type only by the
survey's ``contains`` edge, and ``contains`` is no link (:mod:`.graph`: the
file ``contains`` every unit). So the links alone decide where a method goes,
and a type can land in one part with most of its methods in others.

REPORTED, NOT PREVENTED. Keeping a type's methods with it would be a second
objective beside cohesion (ADR-0068 ruling 2 keeps to one), and for a file
that is one type and its methods it would leave nothing to cut, which is the
case the one-type file of Java is opened for. So the proposal stands, and
the report lists each type whose members sit in another part, with how many
and where, and says what the language makes that cost (:func:`cost`).

WHAT IT COSTS, by what one part is in the language (:func:`..cycles.split_unit`):

* a module of the same crate (Rust): a struct's fields are private to the
  module that declares it, so a method moved to a sibling module reaches
  them only if they are made ``pub(super)`` or wider:
  ``wider_field_visibility``.
* a file of the same package (Go): files of one package share its names:
  ``none``.
* anything else: ``unknown``: this command knows the answer for those two
  languages only.

An opened type is left out: the report already says its members became units.

NOT PLACED IS NOT APART. ``unconnected`` holds what the proposal did not
place, so a type there is in no part its members could be apart from, and a
member there is not "elsewhere". A type with no same-file link is placed
with the part that holds most of its members first (:mod:`.partition`, step
4), so it is ``unconnected`` only when none of its members was placed. On
the third trial 61 of the 174 types listed were themselves ``unconnected``,
and for 20 of them every member sat in ONE part, under a sentence about what
moving a method away from its type costs.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Mapping, Sequence

from .partition import UNCONNECTED
from .units import FileUnits, openable_kinds

_COST: dict[str, str] = {
    "module_same_crate": "wider_field_visibility",
    "file_same_package": "none",
}


def cost(split_unit: str) -> str:
    """What a member in another part than its type costs (module docstring)."""
    return _COST.get(split_unit, "unknown")


def held(edges: Sequence[Mapping[str, Any]], fu: FileUnits) -> dict[str, set[str]]:
    """Per type that is a unit and was not opened: the units that are its members
    (the survey's ``contains`` edges from the type to a node of another unit)."""
    by_id = {u.id: u for u in fu.units}
    holders = openable_kinds()
    members: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        if edge.get("type") != "contains":
            continue
        holder = by_id.get(str(edge.get("src")))
        member = fu.unit_of.get(str(edge.get("dst")))
        if (holder is not None and member is not None and member != holder.id
                and holder.kind in holders and not holder.opened):
            members[holder.id].add(member)
    return dict(members)


def apart(
    members: Mapping[str, set[str]], fu: FileUnits, part_of: Mapping[str, str],
) -> list[dict[str, Any]]:
    """The placed types with a placed member in another part, most members
    elsewhere first. ``members`` is :func:`held`'s answer."""
    by_id = {u.id: u for u in fu.units}
    found: list[dict[str, Any]] = []
    for holder_id, units in members.items():
        if part_of[holder_id] == UNCONNECTED:
            continue
        elsewhere: defaultdict[str, int] = defaultdict(int)
        for unit in units:
            if part_of[unit] not in (part_of[holder_id], UNCONNECTED):
                elsewhere[part_of[unit]] += 1
        if elsewhere:
            holder = by_id[holder_id]
            found.append({
                "type": holder_id, "name": holder.name, "part": part_of[holder_id],
                "members": len(units), "members_elsewhere": sum(elsewhere.values()),
                "elsewhere": dict(sorted(elsewhere.items())),
            })
    found.sort(key=lambda t: (-t["members_elsewhere"], by_id[t["type"]].start_line, t["type"]))
    return found
