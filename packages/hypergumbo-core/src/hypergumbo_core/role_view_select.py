# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compile a role-view spec and a survey into the graph a map shows.

:func:`build_view` is a function of the survey, the spec, the ``--entry`` text
and the I/O hits the caller computed; it reads nothing else. It does not
invent a selection engine of its own where the repository already has one:
each landmark strategy is an existing primitive used as it is used elsewhere.

* ``top_by_centrality`` and ``hide_below_centrality_percentile`` rank with
  :func:`ranking.compute_dampened_centrality`, the score the sketch and
  compact select by, over the whole graph with test edges filtered as
  :func:`ranking.filter_edges_for_ranking` filters them, so a symbol ranks the
  same on a map as in the sketch.
* ``seeds`` resolve as ``slice`` resolves an entry
  (:func:`slice.find_entry_nodes`: id, path, ``module:name``, exact name, then
  a name containing the text), so a domain term names every symbol whose name
  holds it.
* ``slice`` is :func:`slice.slice_graph` from each seed.
* ``entrypoint_roles`` reads the survey's ``entrypoints`` and each kind's role
  (:func:`entrypoint_kinds.role_of`, ADR-0063).
* ``io_boundaries`` takes the chains ``io-boundaries`` computes; the CLI
  layer builds them with the same catalogue resolver (``cli._io_hits``).
* The dashed "no test reaches it" marking is
  :func:`ranking.compute_transitive_test_coverage`, the algorithm the sketch
  and ``test-coverage`` share, and test code is :func:`paths.is_test_node`.

HOW THE PLACES ARE CHOSEN. The universe is every node the ``select`` filters
and the ``suppress`` tier and test knobs admit. Each strategy adds universe
nodes as landmarks under a priority (seeds, entrypoints, I/O, slice,
always-include, centrality). Seeds are kept even when a filter would hide
them: the reader named them. The percentile knob then drops landmarks below
the threshold (seeds excepted), and ``max_nodes`` keeps the best by priority,
then centrality. Every count on the way is kept in :class:`Population`, which
the emitter prints as the map's caption, so a map always says how much of the
repository it stands for (WI-kojof's rule for views).

HOW THE PLACES ARE JOINED. ``direct`` draws the survey's own edges between
shown places. ``trails`` also draws a dashed trail where a shown place
reaches another through at most :data:`TRAIL_HOPS` places the map leaves
out, so a sparse map still shows which landmarks lead to which; a trail is
labelled with how many places it passes, never given an edge type it does
not have.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence

from .entrypoint_kinds import EntrypointKind, role_of
from .ir import Edge, Symbol
from .paths import is_test_node
from .ranking import (
    STATIC_TEST_REACH_BLIND_SPOT,
    compute_dampened_centrality,
    compute_transitive_test_coverage,
    filter_edges_for_ranking,
    get_importance_threshold,
)
from .role_view_spec import ViewSpec, glob_match
from .slice import SliceQuery, find_entry_nodes, slice_graph

__all__ = [
    "MAX_SEEDS",
    "TRAIL_HOPS",
    "IoHit",
    "Population",
    "ViewEdge",
    "ViewError",
    "ViewGraph",
    "ViewNode",
    "build_view",
    "node_frameworks",
]

#: The most left-out places a trail may pass through.
TRAIL_HOPS = 3
#: A trail search stops after visiting this many places, so a hub cannot make
#: one search walk the whole graph.
_TRAIL_VISIT_CAP = 5000
#: A domain term matching more symbols than this keeps the most central.
MAX_SEEDS = 12

_CALLABLE_KINDS = frozenset({"function", "method", "constructor"})
_TEST_REACH_EDGE_TYPES = frozenset({"calls", "dispatches_to"})

# Landmark priorities, lowest first: the order a full map gives up places in.
_P_SEED, _P_ENTRY, _P_IO, _P_SLICE, _P_ALWAYS, _P_TOP = range(6)
_SOURCE_NAMES = {
    _P_SEED: "seed", _P_ENTRY: "entrypoint", _P_IO: "io", _P_SLICE: "slice",
    _P_ALWAYS: "always_include", _P_TOP: "centrality",
}


class ViewError(Exception):
    """A view that cannot be drawn as asked (a missing or unmatched seed)."""


@dataclass(frozen=True)
class IoHit:
    """One call from code onto an I/O primitive (an ``io-boundaries`` chain)."""

    src: str
    dst: str
    boundary: str  # axis: io-boundary
    primitive: str


@dataclass
class ViewNode:
    """One place on the map."""

    id: str
    name: str
    kind: str
    path: str
    language: str
    tier_name: str
    line: Optional[int]
    centrality: float
    priority: int
    group: str
    entry_role: Optional[str] = None
    io: tuple[str, ...] = ()
    frameworks: tuple[str, ...] = ()
    untested: bool = False

    @property
    def source(self) -> str:
        """Which strategy put this place on the map."""
        return _SOURCE_NAMES[self.priority]


@dataclass
class ViewEdge:
    """One road between shown places. ``hops`` > 0 marks a trail."""

    src: str
    dst: str
    type: str
    line: Optional[int] = None
    access_mode: Optional[str] = None
    hops: int = 0
    io_boundary: Optional[str] = None


@dataclass
class Population:
    """What the map stands for: the counts behind its caption."""

    universe: int = 0
    landmarks: int = 0
    hidden_below_percentile: int = 0
    dropped_for_size: int = 0
    shown: int = 0
    seeds_matched: int = 0
    seeds_dropped: int = 0
    untested_marked: int = 0
    callables_marked: int = 0


@dataclass
class ViewGraph:
    """The compiled map, ready for an emitter."""

    spec: ViewSpec
    nodes: list[ViewNode]
    edges: list[ViewEdge]
    population: Population
    seeds: list[str] = field(default_factory=list)
    entry: Optional[str] = None
    notes: list[str] = field(default_factory=list)


def node_frameworks(node: Mapping[str, Any]) -> tuple[str, ...]:
    """The frameworks whose patterns matched ``node`` (``meta.concepts``)."""
    concepts = (node.get("meta") or {}).get("concepts") or []
    names = {c.get("framework") for c in concepts if isinstance(c, Mapping)}
    return tuple(sorted(n for n in names if isinstance(n, str) and n))


def _tier_name(node: Mapping[str, Any]) -> str:
    return str((node.get("supply_chain") or {}).get("tier_name") or "first_party")


def _is_test(node: Mapping[str, Any]) -> bool:
    return is_test_node(str(node.get("path") or ""), node.get("meta"))


def _line(item: Mapping[str, Any]) -> Optional[int]:
    if isinstance(item.get("line"), int):
        return int(item["line"])
    span = item.get("span") or {}
    start = span.get("start_line") if isinstance(span, Mapping) else None
    return start if isinstance(start, int) else None


def _admits(node: Mapping[str, Any], spec: ViewSpec) -> bool:
    sel, sup = spec.select, spec.suppress
    tier = _tier_name(node)
    if sel.tiers and tier not in sel.tiers:
        return False
    if tier in sup.hide_supply_chain_tiers:
        return False
    if sel.symbol_kinds and node.get("kind") not in sel.symbol_kinds:
        return False
    if sel.languages and node.get("language") not in sel.languages:
        return False
    path = str(node.get("path") or "")
    if sel.path_globs and not any(glob_match(path, g) for g in sel.path_globs):
        return False
    if sel.frameworks and not set(node_frameworks(node)) & set(sel.frameworks):
        return False
    return not (sup.hide_tests and _is_test(node))


def _edge_admitted(edge: Mapping[str, Any], spec: ViewSpec) -> bool:
    sel = spec.select
    if sel.edge_types and edge.get("type") not in sel.edge_types:
        return False
    if sel.access_modes:
        mode = (edge.get("meta") or {}).get("access_mode")
        return mode in sel.access_modes
    return True


def _group(node: Mapping[str, Any], spec: ViewSpec) -> str:
    how = spec.group_by
    path = str(node.get("path") or "")
    if how == "none":
        return ""
    if how == "supply_chain_tier":
        return _tier_name(node)
    if how == "language":
        return str(node.get("language") or "(unknown)")
    if how == "framework":
        frameworks = node_frameworks(node)
        return frameworks[0] if frameworks else "(no framework)"
    if _tier_name(node) != "first_party" and (not path or path.startswith("<")):
        return f"({_tier_name(node)})"
    if how == "file":
        return path or "(no file)"
    directory = path.rsplit("/", 1)[0] if "/" in path else "."
    return directory


def _centrality(symbols: list[Symbol],
                edges: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    edge_objs = [Edge.from_dict(dict(e)) for e in edges]
    ranked = filter_edges_for_ranking(edge_objs, symbols)
    return compute_dampened_centrality(symbols, ranked)


def _resolve_seeds(spec: ViewSpec, entry: Optional[str],
                   symbols: list[Symbol], centrality: Mapping[str, float],
                   notes: list[str]) -> tuple[list[str], int]:
    wanted = [s for s in ([entry] if entry else []) + list(spec.landmarks.seeds) if s]
    if spec.seed == "required" and not wanted:
        raise ViewError(f"view {spec.name!r} needs a starting symbol: "
                        "pass --entry NAME (a symbol name, id, path, "
                        "module:name, or a word its names contain)")
    seeds: list[str] = []
    for text in wanted:
        matches = find_entry_nodes(symbols, text)
        if not matches:
            raise ViewError(f"no symbol matches {text!r}")
        for m in matches:
            if m.id not in seeds:
                seeds.append(m.id)
    dropped = 0
    if len(seeds) > MAX_SEEDS:
        dropped = len(seeds) - MAX_SEEDS
        seeds = sorted(seeds, key=lambda i: (-centrality.get(i, 0.0), i))[:MAX_SEEDS]
        notes.append(f"{dropped} more symbols matched; the {MAX_SEEDS} most "
                     "central were kept as starting points")
    return seeds, dropped


def _slice_landmarks(spec: ViewSpec, seeds: Sequence[str], symbols: list[Symbol],
                     edges: Sequence[Mapping[str, Any]],
                     universe: Mapping[str, Mapping[str, Any]],
                     notes: list[str]) -> dict[str, int]:
    walk = spec.landmarks.slice
    if walk is None or not seeds:
        return {}
    edge_objs = [Edge.from_dict(dict(e)) for e in edges
                 if _edge_admitted(e, spec)]
    depths: dict[str, int] = {}
    for seed in seeds:
        query = SliceQuery(entrypoint=seed, max_hops=walk.max_hops,
                           reverse=walk.direction == "reverse",
                           exclude_tests=spec.suppress.hide_tests)
        result = slice_graph(symbols, edge_objs, query)
        if result.limits_hit:
            notes.append(f"the {walk.direction} walk from one starting point "
                         f"stopped at a limit ({', '.join(sorted(result.limits_hit))})")
        for node_id in result.node_ids:
            if node_id in universe:
                depth = result.node_depths.get(node_id, walk.max_hops)
                depths[node_id] = min(depth, depths.get(node_id, depth))
    return depths


def _test_reach(nodes: Sequence[Mapping[str, Any]],
                edges: Sequence[Mapping[str, Any]],
                targets: set[str]) -> set[str]:
    """The ``targets`` no test reaches through calls (static reach only)."""
    if not targets:
        return set()
    tests = {n["id"] for n in nodes
             if n.get("kind") in _CALLABLE_KINDS and _is_test(n)}
    calls = [(e["src"], e["dst"]) for e in edges
             if e.get("type") in _TEST_REACH_EDGE_TYPES]
    reach = compute_transitive_test_coverage(tests, targets, calls)
    return {t for t, by in reach.items() if not by}


def _trails(shown: set[str], adjacency: Mapping[str, list[str]],
            universe: Mapping[str, Any], direct: set[tuple[str, str]]) -> list[ViewEdge]:
    trails: list[ViewEdge] = []
    for start in sorted(shown):
        seen = {start}
        queue: deque[tuple[str, int]] = deque((d, 1) for d in adjacency.get(start, ()))
        found: dict[str, int] = {}
        visits = 0
        while queue and visits < _TRAIL_VISIT_CAP:
            node, depth = queue.popleft()
            visits += 1
            if node in seen:
                continue
            seen.add(node)
            if node in shown:
                if depth > 1:
                    found.setdefault(node, depth - 1)
                continue
            if node not in universe or depth > TRAIL_HOPS:
                continue
            for nxt in adjacency.get(node, ()):
                if nxt not in seen:
                    queue.append((nxt, depth + 1))
        for dst, hops in sorted(found.items()):
            if dst != start and (start, dst) not in direct:
                trails.append(ViewEdge(src=start, dst=dst, type="trail", hops=hops))
    return trails


def build_view(
    behavior_map: Mapping[str, Any],
    spec: ViewSpec,
    *,
    entry: Optional[str] = None,
    io_hits: Iterable[IoHit] = (),
) -> ViewGraph:
    """Compile ``spec`` over ``behavior_map`` into a :class:`ViewGraph`."""
    nodes: list[Mapping[str, Any]] = [n for n in behavior_map.get("nodes", [])
                                      if isinstance(n, Mapping) and n.get("id")]
    edges: list[Mapping[str, Any]] = [e for e in behavior_map.get("edges", [])
                                      if isinstance(e, Mapping) and e.get("src")
                                      and e.get("dst")]
    by_id = {n["id"]: n for n in nodes}
    notes: list[str] = []
    population = Population()

    universe = {i: n for i, n in by_id.items() if _admits(n, spec)}
    population.universe = len(universe)
    # A node missing a field the IR requires still ranks and slices: the
    # survey schema has them all, a hand-edited map may not.
    symbols = [Symbol.from_dict({"name": n["id"], "kind": "", "language": "",
                                 "path": "", **n}) for n in nodes]
    centrality = _centrality(symbols, edges)

    seeds, population.seeds_dropped = _resolve_seeds(spec, entry, symbols,
                                                     centrality, notes)
    population.seeds_matched = len(seeds) + population.seeds_dropped

    priority: dict[str, int] = {}

    def add(node_id: str, level: int) -> None:
        if node_id in universe or level == _P_SEED:
            priority[node_id] = min(level, priority.get(node_id, level))

    for seed in seeds:
        add(seed, _P_SEED)

    roles_by_id: dict[str, str] = {}
    for ep in behavior_map.get("entrypoints", []) or []:
        node_id = ep.get("symbol_id") or ep.get("node_id")
        try:
            role = role_of(EntrypointKind(ep.get("kind")))
        except ValueError:
            continue
        if node_id:
            roles_by_id.setdefault(node_id, role)
            if role in spec.landmarks.entrypoint_roles:
                add(node_id, _P_ENTRY)

    hits = list(io_hits)
    io_by_src: dict[str, set[str]] = {}
    wanted_io = set(spec.landmarks.io_boundaries)
    for hit in hits:
        io_by_src.setdefault(hit.src, set()).add(hit.boundary)
        if hit.boundary in wanted_io:
            add(hit.src, _P_IO)
            add(hit.dst, _P_IO)

    for node_id in _slice_landmarks(spec, seeds, symbols, edges, universe, notes):
        add(node_id, _P_SLICE)

    lm = spec.landmarks
    if lm.always_include_globs or lm.always_include_kinds:
        for node_id, node in universe.items():
            path = str(node.get("path") or "")
            if lm.always_include_globs and not any(
                    glob_match(path, g) for g in lm.always_include_globs):
                continue
            if lm.always_include_kinds and node.get("kind") not in lm.always_include_kinds:
                continue
            add(node_id, _P_ALWAYS)

    if lm.top_by_centrality:
        ranked = sorted(universe, key=lambda i: (-centrality.get(i, 0.0), i))
        for node_id in ranked[:lm.top_by_centrality]:
            add(node_id, _P_TOP)

    population.landmarks = len(priority)

    percentile = spec.suppress.hide_below_centrality_percentile
    if percentile is not None:
        scores = {i: centrality.get(i, 0.0) for i in universe}
        floor = get_importance_threshold(scores, percentile)
        for node_id in [i for i, p in priority.items()
                        if p != _P_SEED and centrality.get(i, 0.0) < floor]:
            del priority[node_id]
            population.hidden_below_percentile += 1

    order = sorted(priority, key=lambda i: (priority[i], -centrality.get(i, 0.0), i))
    kept = order[:spec.suppress.max_nodes]
    population.dropped_for_size = len(order) - len(kept)
    shown = set(kept)

    callables = {i for i in kept if by_id.get(i, {}).get("kind") in _CALLABLE_KINDS
                 and not _is_test(by_id[i])}
    untested = _test_reach(nodes, edges, callables)
    population.callables_marked = len(callables)
    population.untested_marked = len(untested)

    view_nodes = []
    for node_id in kept:
        node = by_id.get(node_id, {"id": node_id})
        view_nodes.append(ViewNode(
            id=node_id, name=str(node.get("name") or node_id),
            kind=str(node.get("kind") or ""), path=str(node.get("path") or ""),
            language=str(node.get("language") or ""), tier_name=_tier_name(node),
            line=_line(node), centrality=centrality.get(node_id, 0.0),
            priority=priority[node_id], group=_group(node, spec),
            entry_role=roles_by_id.get(node_id),
            io=tuple(sorted(io_by_src.get(node_id, ()))),
            frameworks=node_frameworks(node), untested=node_id in untested,
        ))
    population.shown = len(view_nodes)

    view_edges: dict[tuple[str, str, str], ViewEdge] = {}
    adjacency: dict[str, list[str]] = {}
    for edge in edges:
        if not _edge_admitted(edge, spec):
            continue
        src, dst = edge["src"], edge["dst"]
        adjacency.setdefault(src, []).append(dst)
        if src in shown and dst in shown and src != dst:
            key = (src, dst, str(edge.get("type")))
            line = _line(edge)
            prior = view_edges.get(key)
            if prior is None or (line is not None and (prior.line is None or line < prior.line)):
                view_edges[key] = ViewEdge(
                    src=src, dst=dst, type=key[2], line=line,
                    access_mode=(edge.get("meta") or {}).get("access_mode"))
    for hit in hits:
        if hit.boundary in wanted_io and hit.src in shown and hit.dst in shown:
            key = (hit.src, hit.dst, "calls")
            existing = view_edges.get(key)
            if existing is None:
                view_edges[key] = ViewEdge(src=hit.src, dst=hit.dst, type="calls",
                                           io_boundary=hit.boundary)
            else:
                existing.io_boundary = hit.boundary
    result_edges = sorted(view_edges.values(), key=lambda e: (e.src, e.dst, e.type))
    if spec.connect == "trails":
        direct = {(e.src, e.dst) for e in result_edges}
        result_edges.extend(_trails(shown, adjacency, universe, direct))

    if not view_nodes:
        notes.append("nothing in this survey matched the view; check the "
                     "spec's select filters, or the survey's --max-tier")
    if callables:
        notes.append(f"dashed outline: no test reaches it through calls ("
                     f"{STATIC_TEST_REACH_BLIND_SPOT})")
    return ViewGraph(spec=spec, nodes=view_nodes, edges=result_edges,
                     population=population, seeds=seeds, entry=entry, notes=notes)
