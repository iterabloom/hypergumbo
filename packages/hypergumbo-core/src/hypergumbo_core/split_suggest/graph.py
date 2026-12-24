# SPDX-License-Identifier: AGPL-3.0-or-later
"""The same-file graph between units, and each unit's outside-file fingerprint.

WHAT DECIDES THE PARTS (ADR-0068 ruling 2). An edge of the survey whose two
ends are nodes of the file and fall in two different units: a call, a
construction, a reference by name, a decorator, a base type, a module
attribute read, a dispatch. ``contains`` is left out (it is the nesting
:mod:`.units` already rolled up, and the file node ``contains`` every unit,
which would join them all), and so are ``imports``. Only RESOLVED edges count:
an edge with ``is_resolved: false`` names a callee the run declined to choose
(ADR-0064, "unresolved beats a guess"); it is counted and named elsewhere
(:mod:`.unseen`), never turned into a link here.

WHEN AN EDGE BINDS. A split turns every cut edge into an import, and what an
import costs depends on when the edge is used. ``load`` means while the
module is being loaded: a decorator, a base type, or any use whose source is
not a function or method (a module-level statement, a class body, a
variable's initialiser). ``call`` means only when a function runs, which a
lazy import or a forward declaration can satisfy. :mod:`.cycles` reads this.
A third value, ``annotation``, is a Python ``references`` edge whose line
holds the name only inside an annotation that nothing evaluates at run time
(:mod:`.annotation_uses` says which those are, and turns an annotation Python
does read while the module loads into ``load`` whatever its source's kind).

THE OUTSIDE FINGERPRINT. Per unit, the other files whose nodes use it
(``u:<path>``; test files left out, since the reader objective is about the
code, not who tests it) and the other files it uses (``c:<path>``). It does
NOT weigh in the partition: blended at any weight it moved units against their
own same-file edges, and no weight is grounded (ADR-0068 ruling 2). It places
a unit that has no same-file edge at all, and is reported per part.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from ..member_names import member_short_name
from ..paths import is_test_node
from .units import FileUnits

#: Edge types that tie two definitions of a file together.
LINK_EDGE_TYPES: frozenset[str] = frozenset({
    "calls", "instantiates", "references", "decorated_by", "extends", "inherits",
    "implements", "module_attr_ref", "dispatches_to", "wraps", "uses",
})

#: Edge types whose use happens when the module loads, whatever the source.
LOAD_EDGE_TYPES: frozenset[str] = frozenset({"decorated_by", "extends", "inherits", "implements"})

#: Node kinds whose body runs only when called.
CALLABLE_KINDS: frozenset[str] = frozenset({
    "function", "method", "constructor", "getter", "setter", "procedure",
})


@dataclass(frozen=True)
class Link:
    """One same-file edge between two units, as a split would cut it."""

    src_unit: str  # axis: identity
    dst_unit: str  # axis: identity
    edge_type: str  # axis: edge-type
    line: int | None
    binds_at: str  # axis: bounded-enum — "load", "call" or "annotation"

    def as_dict(self) -> dict[str, Any]:
        """The link as it appears in the payload."""
        return {
            "src_unit": self.src_unit, "dst_unit": self.dst_unit, "edge_type": self.edge_type,
            "line": self.line, "binds_at": self.binds_at,
        }


@dataclass
class FileGraph:
    """The links between a file's units and the units' outside fingerprints."""

    links: list[Link]
    weights: dict[tuple[str, str], float]
    fingerprints: dict[str, frozenset[str]] = field(default_factory=dict)
    #: How many outside, non-test files use each unit.
    outside_users: dict[str, int] = field(default_factory=dict)


def pair(a: str, b: str) -> tuple[str, str]:
    """An unordered pair as a key: the smaller id first."""
    return (a, b) if a <= b else (b, a)


def binds_at(edge_type: str, src_kind: str | None) -> str:
    """``load`` or ``call``: when a split's import for this edge is needed."""
    if edge_type in LOAD_EDGE_TYPES or src_kind not in CALLABLE_KINDS:
        return "load"
    return "call"


def build(
    nodes: Sequence[Mapping[str, Any]], edges: Sequence[Mapping[str, Any]], fu: FileUnits,
    annotated: Callable[[int, str], str | None] | None = None,
) -> FileGraph:
    """The same-file links and outside fingerprints of ``fu``'s units.

    ``annotated(line, name)``: when the name on that line is only an
    annotation, when it binds (``load``, ``call`` or ``annotation``); else None.
    """
    by_id = {n["id"]: n for n in nodes if isinstance(n.get("id"), str)}
    links: list[Link] = []
    weights: defaultdict[tuple[str, str], float] = defaultdict(float)
    used_by: dict[str, set[str]] = {u.id: set() for u in fu.units}
    uses: dict[str, set[str]] = {u.id: set() for u in fu.units}
    for edge in edges:
        edge_type = edge.get("type")
        if edge_type not in LINK_EDGE_TYPES and edge_type != "imports":
            continue
        if edge.get("is_resolved") is False:
            continue
        src, dst = edge.get("src"), edge.get("dst")
        src_unit, dst_unit = fu.unit_of.get(str(src)), fu.unit_of.get(str(dst))
        if src_unit is not None and dst_unit is not None:
            if src_unit != dst_unit and edge_type != "imports":
                src_kind = (by_id.get(str(src)) or {}).get("kind")
                line = edge.get("line")
                bound = None
                if annotated is not None and edge_type == "references" and isinstance(line, int):
                    bound = annotated(line, member_short_name(
                        str((by_id.get(str(dst)) or {}).get("name") or "")))
                links.append(Link(
                    src_unit=src_unit, dst_unit=dst_unit, edge_type=str(edge_type),
                    line=line if isinstance(line, int) else None,
                    binds_at=bound or binds_at(str(edge_type), src_kind),
                ))
                weights[pair(src_unit, dst_unit)] += 1.0
            continue
        if dst_unit is not None:
            other = by_id.get(str(src)) or {}
            path = other.get("path")
            if isinstance(path, str) and path != fu.path and not is_test_node(path, other.get("meta")):
                used_by[dst_unit].add(path)
        elif src_unit is not None and edge_type != "imports":
            other = by_id.get(str(dst)) or {}
            path = other.get("path")
            if isinstance(path, str) and path != fu.path:
                uses[src_unit].add(path)
    links.sort(key=lambda link: (link.src_unit, link.dst_unit, link.line or 0, link.edge_type))
    fingerprints = {
        unit: frozenset({f"u:{p}" for p in used_by[unit]} | {f"c:{p}" for p in uses[unit]})
        for unit in used_by
    }
    return FileGraph(
        links=links, weights=dict(weights), fingerprints=fingerprints,
        outside_users={unit: len(paths) for unit, paths in used_by.items()},
    )


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    """Shared over combined, 0.0 when both are empty."""
    union = a | b
    return len(a & b) / len(union) if union else 0.0
