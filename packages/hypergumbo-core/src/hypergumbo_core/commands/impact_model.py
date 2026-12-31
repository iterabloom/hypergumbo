# SPDX-License-Identifier: AGPL-3.0-or-later
"""The answer of ``hypergumbo impact``: which tests reach a symbol, and what
outside the program a run of it can touch. Pure: a map in, one dict out.

Everything the command prints is in the dict :func:`build_impact` returns, so
its text and its JSON cannot disagree. A list is always ``{"total", "shown"}``:
``shown`` is cut to ``limit`` (0 cuts nothing) and ``total`` is not. ``None``
means the map could not say or the question does not arise; an empty list means
it was asked and nothing was found.

THE BACKWARD WALK starts at the target (a type's callables with it) and follows
``change_reach``'s links to whatever uses it, with no limit on distance. It
does not go past a test, or past a file or a type, whose own code runs when it
is loaded and which nothing calls. ``max_hops`` limits what is listed, not what
is counted, and gives way when no test is that near: the nearest ones are then
listed, however far (``tests.listed_to``). Tests are grouped by the immediate
caller they come through, and a test that comes through two is in both groups.
Set-up code, helpers and load-time code that reach the target are not tests;
they are listed apart, a helper or set-up only when no listed test already
comes through it.

THE FORWARD WALK follows the same links the other way, never into test code
unless the target is test code itself, and classifies the calls it passes with
the I/O catalogues. A site is what the code on the way can do, not what a run
does.

WHAT THE WALKS DO NOT FOLLOW IS REPORTED. An unresolved call is on no path. By
its name and arguments it may still run a function of the repository
(``dead_code_evidence.unresolved_call_edges``, ``tied_overload_edges``,
``change_reach.open_constructions``):
backward those callers are ``possible_callers``; forward those functions are
``effects.possible_calls``, each with the I/O it leads to, since "no I/O found"
is false comfort where a call on the way could not be tied to its target. A
call into a library whose source was not read is counted in
``effects.unknown``.

The two walks see what ``test-coverage`` sees and more: they follow
constructors, dispatch and held functions, and count tests without the code
that serves them, so the two commands can differ on one function.
"""
from __future__ import annotations

from collections.abc import Collection
from collections import Counter
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..axis_meta_keys import call_family_edge_types
from ..change_reach import (
    CALLABLE_KINDS,
    HELPER,
    SETUP,
    TEST,
    Step,
    Walk,
    change_steps,
    nearest,
    open_constructions,
    place,
    roles_of_test_code,
)
from ..dead_code_structure import call_family
from ..io_boundary import boundaries_of, compute_boundary_map, untraced_modules
from ..reach_by_tests import is_test_symbol
from ..symbol_kinds import container_kind_names, type_like_kind_names
from .dead_code_evidence import tied_overload_edges, unresolved_call_edges
from .io_boundaries import _rehydrate_io_boundary_edges

Row = dict[str, Any]
#: ``languages -> (catalogue by language, languages that have none)``.
CatalogsFor = Callable[[set[str]], tuple[dict[str, Any], Collection[str]]]


def same_declaration_groups(
    ids: Iterable[str], nodes: Sequence[Mapping[str, Any]], edges: Iterable[Mapping[str, Any]],
) -> list[list[str]]:
    """``ids`` split into the symbols they are, in the order of their places.

    Several nodes are one symbol (the overloads of a method, a property's
    getter and setter) when they share a file, a qualified name and the
    smallest callable or type written around them, and none is a field of an
    object literal. Two functions ``handler`` inside two others, or the
    ``list`` of two literals, have one qualified name and are two symbols."""
    by_id = {node["id"]: node for node in nodes}
    fields = {
        edge["dst"] for edge in edges
        if (edge.get("meta") or {}).get("evidence_type") == "object_field_reference"
    }
    named: dict[tuple[str, str], list[str]] = {}
    for i in sorted(ids, key=lambda i: place(by_id[i])):
        node = by_id[i]
        name = node.get("qualified_name") or node["name"]
        named.setdefault((node.get("path") or "", name), []).append(i)

    kinds = CALLABLE_KINDS | type_like_kind_names()
    groups: dict[tuple[str, ...], list[str]] = {}
    for (path, name), members in named.items():
        apart = len(members) > 1 and not fields.isdisjoint(members)
        around = [
            node for node in nodes if node.get("path") == path and node.get("kind") in kinds
        ] if len(members) > 1 else []
        for i in members:
            scope = i if apart else _enclosing(by_id[i], around)
            groups.setdefault((path, name, scope), []).append(i)
    return list(groups.values())


def _extent(node: Mapping[str, Any]) -> tuple[tuple[int, int], tuple[int, int]]:
    span = node.get("span") or {}
    return (
        (span.get("start_line") or 0, span.get("start_col") or 0),
        (span.get("end_line") or 0, span.get("end_col") or 0),
    )


def _enclosing(node: Mapping[str, Any], around: Iterable[Mapping[str, Any]]) -> str:
    """The id of the smallest of ``around`` whose span holds the node's, or ``""``."""
    first, last = _extent(node)
    holders = [
        (start, end, other["id"]) for other in around
        for start, end in [_extent(other)]
        if start <= first and last <= end and (start, end) != (first, last)
    ]
    # Spans nest, so of those that hold the node the smallest starts last.
    return max(holders, key=lambda h: (h[0], (-h[1][0], -h[1][1]), h[2]))[2] if holders else ""


class _Map:
    """A behavior map's links both ways, its test roles, and how a node, a step
    and a list are written in the answer."""

    def __init__(self, behavior_map: Mapping[str, Any], limit: int) -> None:
        self.nodes: list[Row] = behavior_map["nodes"]
        self.edges: list[Row] = behavior_map["edges"]
        self.by_id = {node["id"]: node for node in self.nodes}
        self.limit = limit
        self.roles = roles_of_test_code(self.nodes, self.edges)
        self.containers = container_kind_names()
        self.steps = change_steps(self.nodes, self.edges)
        self.users: dict[str, list[tuple[str, Step]]] = {}
        self.used: dict[str, list[tuple[str, Step]]] = {}
        for step in self.steps:
            self.users.setdefault(step.dst, []).append((step.src, step))
            self.used.setdefault(step.src, []).append((step.dst, step))
        #: Every unresolved call with a callable it may run.
        self.open_calls = list({
            (id(edge), callee): (edge, callee)
            for find in (tied_overload_edges, unresolved_call_edges, open_constructions)
            for edge, callee in find(self.nodes, self.edges)
        }.values())

    def is_container(self, i: str) -> bool:
        return self.by_id[i]["kind"] in self.containers

    def ends_backward(self, i: str) -> bool:
        return self.roles.get(i) == TEST or self.is_container(i)

    def place(self, i: str) -> tuple[str, int, str]:
        return place(self.by_id[i])

    def node(self, i: str) -> Row:
        node = self.by_id[i]
        return {
            "id": i,
            "name": "<module level>" if node["kind"] == "file" else node["name"],
            "kind": node["kind"],
            "language": node.get("language"),
            "path": node.get("path") or "",
            "line": (node.get("span") or {}).get("start_line"),
        }

    def step(self, step: Step) -> Row:
        return {
            **self.node(step.dst),
            "from_line": step.line,
            "relation": step.relation,
            "basis": "declared" if step.declared else "inferred",
            "one_of": step.one_of,
            "resolved_by": list(step.resolved_by),
            "edge_id": step.edge_id,
        }

    def listed(self, rows: Sequence[Any]) -> Row:
        return {"total": len(rows), "shown": list(rows[:self.limit] if self.limit else rows)}


def build_impact(
    behavior_map: Mapping[str, Any], target_ids: Iterable[str], catalogs_for: CatalogsFor, *,
    max_hops: int, limit: int, first_party_packages: frozenset[str] = frozenset(),
) -> Row:
    """What reaches the targets and what they can reach (module docstring):
    ``targets``, ``tests``, ``other_callers``, ``also_reached_by``,
    ``possible_callers`` and ``effects``. ``catalogs_for`` is asked once, for
    the languages of the forward walk alone."""
    graph = _Map(behavior_map, limit)
    targets = sorted(set(target_ids), key=graph.place)
    start = list(dict.fromkeys([*targets, *(
        edge["dst"] for edge in graph.edges
        if edge["type"] == "contains" and edge["src"] in targets
        and graph.by_id.get(edge["dst"], {}).get("kind") in CALLABLE_KINDS
    )]))
    return {
        "targets": [graph.node(i) for i in targets],
        **_reached_by(graph, targets, start, max_hops),
        "effects": _effects(graph, start, catalogs_for, first_party_packages),
    }


def _reached_by(graph: _Map, targets: list[str], start: list[str], max_hops: int) -> Row:
    """The backward half: tests, other callers, and what is neither."""
    roles = graph.roles
    walk = nearest(start, graph.users, graph.by_id, stop=graph.ends_backward)

    def rank(i: str) -> tuple[int, int, tuple[str, int, str]]:
        return walk.depth[i], walk.inferred[i], graph.place(i)

    reached = sorted((i for i in walk.depth if walk.depth[i]), key=rank)
    tests = [i for i in reached if roles.get(i) == TEST]
    listed_to = max(max_hops, walk.depth[tests[0]]) if tests else None

    in_survey = sum(role == TEST for role in roles.values())
    families = {call_family(graph.by_id[i].get("language")) for i in targets}
    with_tied_call = len({
        step.src for step in graph.steps
        if roles.get(step.src) == TEST and step.relation in call_family_edge_types()
        and call_family(graph.by_id[step.dst].get("language")) in families
        and not is_test_symbol(graph.by_id[step.dst])
    })
    if tests:
        status = "found"
    elif not in_survey:
        status = "no_test_code"
    elif not with_tied_call:
        status = "no_test_calls_tied"
    else:
        status = "none_found"

    groups, untested = _groups(graph, walk, start, reached, listed_to or 0)
    # How far each node is from the nearest listed test, to leave out the
    # helpers and set-up a listed test comes through.
    from_tests = nearest(
        [i for i in tests if walk.depth[i] <= (listed_to or 0)], graph.used, graph.by_id,
        stop=graph.ends_backward, within=listed_to,
    ).depth
    also = [
        {**graph.node(i), "steps": walk.depth[i], "role": roles.get(i, "load")}
        for i in reached
        if graph.is_container(i) or (
            roles.get(i) in (SETUP, HELPER)
            and (i not in from_tests or from_tests[i] + walk.depth[i] > (listed_to or 0))
        )
    ]
    return {
        "tests": {
            "status": status,
            "in_survey": in_survey,
            "with_tied_call": with_tied_call,
            "listed_to": listed_to,
            "by_steps": {
                str(depth): count
                for depth, count in sorted(Counter(walk.depth[i] for i in tests).items())
            },
            "groups": None if status == "no_test_calls_tied" else graph.listed(groups),
        },
        "other_callers": graph.listed([graph.node(i) for i in untested if i not in roles]),
        "also_reached_by": graph.listed(also),
        "possible_callers": graph.listed(_possible_callers(graph, walk, start, bool(tests))),
    }


def _groups(
    graph: _Map, walk: Walk, start: list[str], reached: list[str], listed_to: int,
) -> tuple[list[Row], list[str]]:
    """The tests within ``listed_to`` steps by the immediate caller they come
    through, and the immediate callers no such test comes through. The direct
    group is first; then the nearest test, then the fewest tests, since a
    narrow caller says more than a constructor every test runs."""
    def written(
        through: str | None, near: Walk, tests: list[str], last: list[Step],
    ) -> Row:
        extra = len(last)
        path, at = [], tests[0]
        while at in near.via:
            path.append(near.via[at])
            at = near.via[at].dst
        return {
            "through": graph.node(through) if through else None,
            "tests": graph.listed([
                {**graph.node(i), "steps": near.depth[i] + extra} for i in tests
            ]),
            "path": [graph.step(step) for step in [*path, *last]],
        }

    callers = [i for i in reached if walk.depth[i] == 1]
    direct = [i for i in callers if graph.roles.get(i) == TEST]
    groups, untested = [], []
    for caller in callers:
        if graph.ends_backward(caller):
            continue
        near = nearest(
            [caller], graph.users, graph.by_id,
            stop=graph.ends_backward, skip=start, within=listed_to - 1,
        )
        tests = sorted(
            (i for i in near.depth if graph.roles.get(i) == TEST),
            key=lambda i: (near.depth[i], near.inferred[i], graph.place(i)),
        )
        if tests:
            order = near.depth[tests[0]], len(tests), graph.place(caller)
            groups.append((order, written(caller, near, tests, [walk.via[caller]])))
        else:
            untested.append(caller)
    groups.sort(key=lambda group: group[0])
    rows = [row for _order, row in groups]
    return ([written(None, walk, direct, [])] if direct else []) + rows, untested


def _possible_callers(
    graph: _Map, walk: Walk, start: list[str], tested: bool,
) -> list[Row]:
    """Callers of an unresolved call that may run the target; when no test was
    found, that may run anything on the way to it. One row per caller."""
    wanted = set(start) if tested else {i for i in walk.depth if not graph.is_container(i)}
    best: dict[str, tuple[tuple[Any, ...], str, int | None]] = {}
    for edge, onto in graph.open_calls:
        caller, line = edge["src"], edge.get("line")
        if onto not in wanted or caller in walk.depth or caller not in graph.by_id:
            continue
        key = (
            walk.depth[onto], caller not in graph.roles, graph.place(caller),
            line or 0, graph.place(onto),
        )
        if caller not in best or key < best[caller][0]:
            best[caller] = key, onto, line
    return [
        {
            **graph.node(caller), "from_line": line,
            "test_code": caller in graph.roles, "onto": graph.node(onto),
        }
        for caller, (_key, onto, line) in sorted(best.items(), key=lambda item: item[1][0])
    ]


def _effects(
    graph: _Map, start: list[str], catalogs_for: CatalogsFor, first_party: frozenset[str],
) -> Row:
    """The forward half: the outside systems on the way, and the unresolved
    calls on the way that may lead to more."""
    by_id = graph.by_id
    outside: Collection[str] = () if any(i in graph.roles for i in start) else graph.roles

    def code_from(origins: Iterable[str]) -> tuple[Walk, set[str]]:
        walk = nearest(origins, graph.used, by_id, stop=graph.is_container, skip=outside)
        return walk, {i for i, d in walk.depth.items() if not d or not graph.is_container(i)}

    walk, on_way = code_from(start)
    open_calls: dict[str, list[Mapping[str, Any]]] = {}
    for edge, callee in graph.open_calls:
        if edge["src"] in on_way and callee not in walk.depth and callee not in outside:
            open_calls.setdefault(callee, []).append(edge)
    _beyond, behind = code_from(open_calls)

    def languages(ids: Iterable[str]) -> set[str]:
        return {language for i in ids if (language := by_id[i].get("language"))}

    catalogs, unsupported = catalogs_for(languages(on_way | behind))
    raw = [
        edge for edge in graph.edges
        if (edge["src"] in on_way or edge["src"] in behind)
        and (edge["type"] in call_family_edge_types() or edge["type"] == "module_attr_ref")
    ]
    stamped = _rehydrate_io_boundary_edges(raw)
    boundary_map = compute_boundary_map(
        stamped, catalogs, nodes_by_id=by_id, first_party_packages=first_party,
    )

    sites: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
    sources: dict[str, set[str]] = {}
    for edge, light in zip(raw, stamped, strict=True):
        src, meta = edge["src"], light.meta or {}
        for boundary in boundaries_of(meta):
            sources.setdefault(boundary, set()).add(src)
            if src in on_way:
                sites.setdefault((boundary, meta["io_primitive"]), []).append((
                    walk.depth[src], graph.place(src), edge.get("line") or 0,
                    meta.get("io_unvouched") is True, len(meta.get("call_lines") or [0]), src,
                ))
    calls = []
    for (boundary, primitive), found in sorted(
        sites.items(), key=lambda item: (min(item[1]), item[0]),
    ):
        steps, _place, line, community, _count, caller = min(found)
        path, at = [], caller
        while at in walk.via:
            path.append(graph.step(walk.via[at]))
            at = walk.via[at].src
        calls.append({
            "boundary": boundary, "primitive": primitive, "caller": graph.node(caller),
            "line": line or None, "steps": steps, "sites": sum(site[4] for site in found),
            "community_row": community, "path": path[::-1],
        })

    here, missing = languages(on_way), languages(on_way) & set(unsupported)
    potential = boundary_map.entries.get("external_potential")
    unread = [
        chain for chain in (potential.chains if potential else ())
        if chain.io_edge_src in on_way and not chain.first_party
    ]
    modules = {name for names in untraced_modules(unread).values() for name in names}
    return {
        "status": "found" if calls else "not_checked" if missing and missing == here
        else "none_found",
        "calls": graph.listed(calls),
        "unresolved_calls": len({id(edge) for edges in open_calls.values() for edge in edges}),
        "possible_calls": graph.listed(
            _possible_calls(graph, walk, open_calls, sources, outside, set(unsupported)),
        ),
        "unknown": {
            "calls": len(unread),
            "modules": graph.listed(sorted(modules)),
        },
        "languages_without_catalogue": sorted(missing),
    }


def _possible_calls(
    graph: _Map, walk: Walk, open_calls: Mapping[str, list[Mapping[str, Any]]],
    sources: Mapping[str, set[str]], outside: Collection[str], unsupported: set[str],
) -> list[Row]:
    """One row per function an unresolved call on the way may run: the first
    such call, how many there are, and the boundaries the function leads to
    (``None`` where its language has no catalogue)."""
    leads_to: dict[str, set[str]] = {callee: set() for callee in open_calls}
    for boundary, callers in sources.items():
        origins = [i for i in callers if not graph.is_container(i)]
        above = nearest(
            origins, graph.users, graph.by_id, stop=graph.is_container, skip=outside,
        ).depth
        for callee in leads_to.keys() & above.keys():
            leads_to[callee].add(boundary)

    rows = []
    for callee, edges in open_calls.items():
        first = min(edges, key=lambda e: (
            walk.depth[e["src"]], graph.place(e["src"]), e.get("line") or 0,
        ))
        reaches = None if graph.by_id[callee].get("language") in unsupported else sorted(
            leads_to[callee])
        order = not reaches, walk.depth[first["src"]], graph.place(callee)
        rows.append((order, {
            **graph.node(callee), "caller": graph.node(first["src"]),
            "from_line": first.get("line"), "sites": len(edges), "reaches": reaches,
        }))
    return [row for _order, row in sorted(rows, key=lambda item: item[0])]
