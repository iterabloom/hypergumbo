# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cut one file of a survey into units: the pieces a split moves whole.

A UNIT is a top-level definition of the file: a function, a type with all its
members, a module-level variable. A node nested inside another node's line
span (a method in its class, a field in its struct, a nested function) rolls
up to the outermost node that holds it, because moving a member without its
type is not a split of the file, it is a change of the type.

CONTAINERS ARE NOT UNITS. A node of kind ``file``, ``module``, ``package`` or
``namespace`` spans the file (or a block of it) and holds definitions rather
than being one: its children are the units. A C# file is often one namespace
around one class; the namespace is skipped and the class is the unit.

A STAND-IN IS NOT A UNIT. A survey also holds nodes that mark a SITE and
declare nothing: a route registration, an event subscriber, a message
sender, an HTTP or subprocess call (ADR-0031 Class B; a route marker "is a
synthetic stand-in for the ROUTE, not a declaration"). They carry a truthy
``protocol_origin``, the mark the spec validator ties to them both ways, and
that is the test here: not ``meta.framework_role``, which a real declaration
can carry (a proto ``rpc``), and not a missing language. A stand-in is
counted (``stand_ins``) and left out of the units and of ``unit_of``, so it
is no definition, covers no line, and its edges are no links: wherever it
sits, including a route the materializer gives the whole file's span.

THE ONE-TYPE FILE. In Java, C# and PHP a file is usually one class, so the
file has one unit and nothing to cut. When one unit covers at least
:data:`DOMINANT_SHARE` of the lines the units cover, is of a kind that holds
members (:func:`openable_kinds`) and holds at least two direct children, the
type is opened: its direct children become units, and the type itself stays
as a unit of its own (its declaration, its header lines). A split then
proposes moving members into new types, which is the only split such a file
has. The opened types are reported (``opened_types``), because that proposal
changes a type, not a module, and every unit that came out of one is tied to
the outermost type it came out of (``owner_of``). The test repeats until no
unit dominates (a class whose one inner class holds everything opens twice).

A FUNCTION IS NEVER OPENED, whatever share of the file it covers: a nested
function reads its enclosing function's locals and cannot move to another
module. That holds for a file wrapped whole in an immediately-invoked
function and for a test file's outer ``describe`` callback too: the survey
records each as one anonymous function, and telling a wrapper from a callback
would rest on the name an analyzer gives it. A unit that dominates and was
not opened is named (``dominant``), so the report can say that the file is,
in the main, one definition.

NODES WITH NO SPAN cannot be placed by line and are counted
(``no_span``), never guessed into a unit.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from ..symbol_kinds import container_kind_names

#: Kinds that hold definitions rather than being one.
CONTAINER_KINDS: frozenset[str] = frozenset({"file", "module", "package", "namespace"})

#: A unit covering at least this share of the units' lines is opened into its
#: members (the one-class file).
DOMINANT_SHARE = 0.8


def openable_kinds() -> frozenset[str]:
    """The kinds that hold members and are units: every kind the symbol-kind
    registry says owns members, less the ones that are never a unit here."""
    return container_kind_names() - CONTAINER_KINDS


@dataclass
class Unit:
    """One piece a split moves whole."""

    id: str  # axis: identity
    name: str  # axis: free-text — the definition's own name, for reading
    kind: str  # axis: symbol-kind
    start_line: int
    end_line: int
    lines: int
    node_ids: list[str] = field(default_factory=list)
    #: True for a type left behind as its own declaration after it was opened.
    opened: bool = False

    def as_dict(self) -> dict[str, Any]:
        """The unit as it appears in the payload."""
        return {
            "id": self.id, "name": self.name, "kind": self.kind,
            "start_line": self.start_line, "end_line": self.end_line,
            "lines": self.lines, "opened_type": self.opened,
        }


@dataclass
class FileUnits:
    """The units of one file, and how every node of the file maps to one."""

    path: str  # axis: free-text — the repository-relative path, as the survey writes it
    language: str | None  # axis: language
    units: list[Unit]
    unit_of: dict[str, str]
    opened_types: list[str]
    no_span: int
    #: Nodes of the file that stand in for a site (module docstring), not units.
    stand_ins: int = 0
    #: Unit id -> the outermost opened type it came out of (that type's own
    #: unit included).
    owner_of: dict[str, str] = field(default_factory=dict)
    #: The unit that covers :data:`DOMINANT_SHARE` of the units' lines and was
    #: not opened, if there is one.
    dominant: str | None = None


def span_of(node: Mapping[str, Any]) -> tuple[int, int] | None:
    """The node's first and last line, or None when it has no usable span."""
    span = node.get("span") or {}
    start, end = span.get("start_line"), span.get("end_line")
    if not isinstance(start, int) or not isinstance(end, int) or start < 1 or end < start:
        return None
    return start, end


def strictly_inside(inner: tuple[int, int], outer: tuple[int, int]) -> bool:
    """Whether ``inner`` lies within ``outer`` and is not the same span."""
    return outer[0] <= inner[0] and inner[1] <= outer[1] and inner != outer


def _roots(ids: Sequence[str], spans: Mapping[str, tuple[int, int]]) -> list[str]:
    """The ids not nested inside another id's span, in line order.

    Two nodes with the same span (an analyzer that records a decorated
    function and its decorator line together) are both roots; the sort keeps
    the order fixed.
    """
    ordered = sorted(ids, key=lambda i: (spans[i][0], -spans[i][1], i))
    roots: list[str] = []
    for node_id in ordered:
        if not any(strictly_inside(spans[node_id], spans[r]) for r in roots):
            roots.append(node_id)
    return roots


def _members(root: str, ids: Sequence[str], spans: Mapping[str, tuple[int, int]]) -> list[str]:
    return [i for i in ids if strictly_inside(spans[i], spans[root])]


def file_units(nodes: Sequence[Mapping[str, Any]], path: str) -> FileUnits:
    """Cut the nodes of ``path`` into units (module docstring)."""
    by_id: dict[str, Mapping[str, Any]] = {}
    spans: dict[str, tuple[int, int]] = {}
    no_span = 0
    stand_ins = 0
    language: str | None = None
    for node in nodes:
        if node.get("path") != path or node.get("kind") in CONTAINER_KINDS:
            continue
        node_id = node.get("id")
        if not isinstance(node_id, str):
            continue
        if node.get("protocol_origin"):
            stand_ins += 1
            continue
        span = span_of(node)
        if span is None:
            no_span += 1
            continue
        by_id[node_id] = node
        spans[node_id] = span
        if language is None and node.get("language"):
            language = str(node.get("language"))

    ids = sorted(spans)
    pending = _roots(ids, spans)
    leaders: dict[str, list[str]] = {}
    opened: list[str] = []
    owner_of: dict[str, str] = {}
    dominant: str | None = None
    openable = openable_kinds()
    while True:
        groups = {r: _members(r, ids, spans) for r in pending}
        total = sum(spans[r][1] - spans[r][0] + 1 for r in pending)
        big = max(pending, key=lambda r: (spans[r][1] - spans[r][0], r), default=None)
        if big is None:
            break
        big_lines = spans[big][1] - spans[big][0] + 1
        children = _roots(groups[big], spans)
        dominates = big_lines / total >= DOMINANT_SHARE
        if not dominates or by_id[big].get("kind") not in openable or len(children) < 2:
            if dominates:
                dominant = big
            for root in pending:
                leaders[root] = [root] + groups[root]
            break
        opened.append(big)
        leaders[big] = [big]
        owner = owner_of.setdefault(big, big)
        owner_of.update(dict.fromkeys(children, owner))
        pending = [r for r in pending if r != big] + children

    units: list[Unit] = []
    unit_of: dict[str, str] = {}
    for root in sorted(leaders, key=lambda r: (spans[r][0], r)):
        node = by_id[root]
        start, end = spans[root]
        is_opened = root in opened
        lines = end - start + 1
        if is_opened:
            covered = sum(
                spans[c][1] - spans[c][0] + 1
                for c in _roots(_members(root, ids, spans), spans)
            )
            lines = max(1, lines - covered)
        unit = Unit(
            id=root, name=str(node.get("name") or root), kind=str(node.get("kind") or ""),
            start_line=start, end_line=end, lines=lines, node_ids=sorted(leaders[root]),
            opened=is_opened,
        )
        units.append(unit)
        for node_id in leaders[root]:
            unit_of[node_id] = root
    return FileUnits(
        path=path, language=language, units=units, unit_of=unit_of,
        opened_types=[str(by_id[o].get("name") or o) for o in opened], no_span=no_span,
        stand_ins=stand_ins, owner_of=owner_of, dominant=dominant,
    )
