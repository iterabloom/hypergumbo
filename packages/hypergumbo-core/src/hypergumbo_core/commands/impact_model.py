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
does not go past a test, past a file, or past a type whose body runs when it is
loaded and not when an object is made. ``max_hops`` limits what is listed, not what
is counted, and gives way when no test is that near: the nearest ones are then
listed, however far (``tests.listed_to``). Tests are grouped by the immediate
caller they come through, and a test that comes through two is in both groups.
``also_reached_by`` lists the other test code, and the bodies of files and types
(``role`` ``body``), that reach the target, unless a listed test comes through
them. In a test file such a body may hold the tests, as RSpec's ``it`` blocks.

THE FORWARD WALK follows the same links the other way, never into test code
unless the target is test code itself, and classifies the calls it passes with
the I/O catalogues. A site is what the code on the way can do, not what a run
does.

WHAT THE WALKS DO NOT FOLLOW IS REPORTED. An unresolved call is on no path. One
the survey bound to a module that is not the repository's own runs none of its
functions, except a method that overrides the one called: ``thread.run()`` may
run its ``Worker(Thread).run`` (:meth:`_Map.foreign`). Any other may run what
its name and arguments fit (``dead_code_evidence.unresolved_call_edges``,
``tied_overload_edges``, ``change_reach.open_constructions``): backward those
callers are ``possible_callers``; forward those functions are
``effects.possible_calls``, each with the I/O it leads to. "No I/O found" is
false comfort where a call on the way was not tied, so each is in one count:
``unresolved_calls`` when a function the walk did not reach fits it, ``unknown``
when it goes into a library whose source was not read, else ``unmatched``.
Calls on values of the language itself are in none.
"""
from __future__ import annotations

from collections.abc import Collection
from collections import Counter
from pathlib import PurePosixPath
from typing import Any, Callable, Final, Iterable, Mapping, Sequence

from ..axis_meta_keys import call_family_edge_types
from ..change_reach import (
    CALLABLE_KINDS,
    TEST,
    Step,
    Walk,
    change_steps,
    nearest,
    open_constructions,
    place,
    roles_of_test_code,
    runs_when_constructed,
)
from ..argument_fit import TABLES
from ..dead_code_structure import call_family
from ..edge_types import INHERITANCE_EDGE_TYPES
from ..io_boundary import (
    ECOSYSTEM_STDLIB,
    _UNRESOLVED_MODULE_PLACEHOLDERS_IO,
    analyzed_modules,
    boundaries_of,
    compute_boundary_map,
    is_first_party_module,
    is_first_party_package,
    module_hint_disjuncts,
    normalize_module_separators,
)
from ..ir import module_slot_lists_call_site_homes, symbol_path_slot, target_module_slot
from ..linkers.inherited_calls import _STDLIB_BASE_METHODS
from ..member_names import member_short_name
from ..reach_by_tests import is_test_symbol
from ..receiver_origin import BUILTIN_VALUE, stated
from ..symbol_kinds import container_kind_names, type_like_kind_names
from .dead_code_evidence import tied_overload_edges, unresolved_call_edges
from .io_boundaries import _rehydrate_io_boundary_edges

Row = dict[str, Any]
#: A line that calls an I/O primitive: boundary, primitive, caller, line.
Site = tuple[str, str, str, int]
#: Go imports the repository's own code by its whole path, JavaScript by one relative
#: to the file (:meth:`_Map.beside`) or, not read here, to a configured directory.
_OWN_IMPORTS_ARE_PATHS: Final = frozenset({"go", "javascript", "typescript"})
#: Languages in which a repository adds no method to a value of the language itself.
_VALUES_ARE_CLOSED: Final = frozenset({"python", "java", "go", "php", "javascript", "typescript"})
#: The names every ``str``, ``dict`` and the like answers to.
_BUILTIN_METHODS: Final = frozenset().union(*_STDLIB_BASE_METHODS.values())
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


def _basis(step: Step) -> str:
    return "declared" if step.declared else "inferred"


class _Map:
    """A behavior map's links both ways, its test roles, and how a node, a step
    and a list are written in the answer."""

    def __init__(
        self, behavior_map: Mapping[str, Any], limit: int, packages: frozenset[str],
    ) -> None:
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
        self.packages = packages
        # Of the files nothing calls from, only a script can be a module: a page
        # ``docs/stripe.md`` does not make the package ``stripe`` the repository's.
        files = [
            node["id"] for node in self.nodes
            if node["kind"] == "file" and node.get("language") in ("javascript", "typescript")
        ]
        self.read = analyzed_modules([*files, *(edge["src"] for edge in self.edges)])
        types = [n for n in self.nodes if n["kind"] in type_like_kind_names() | {"module"}]
        self.types = {
            normalize_module_separators(name)
            for node in types for name in (node["name"], node.get("qualified_name")) if name
        }
        self.members = {
            member_short_name(node["name"]) for node in self.nodes if node["kind"] in CALLABLE_KINDS
        }
        family = call_family_edge_types()
        self.tied = {
            (edge["src"], line, member_short_name(self.by_id[edge["dst"]]["name"]))
            for edge in self.edges
            if edge["type"] in family and edge.get("is_resolved") is not False
            and edge["dst"] in self.by_id
            for line in (edge.get("meta") or {}).get("call_lines") or [edge.get("line")]
        }
        self.holder = {e["dst"]: e["src"] for e in self.edges if e["type"] == "contains"}
        self.bases: dict[str, set[str]] = {}
        self.heirs: dict[str, set[str]] = {}
        for edge in self.edges:
            if edge["type"] in INHERITANCE_EDGE_TYPES:
                self.bases.setdefault(edge["src"], set()).add(edge["dst"])
                self.heirs.setdefault(edge["dst"], set()).add(edge["src"])
        #: Every unresolved call with a callable whose name and arguments fit it.
        self.open_calls = list({
            (id(edge), callee): (edge, callee)
            for find in (tied_overload_edges, unresolved_call_edges, open_constructions)
            for edge, callee in find(self.nodes, self.edges) if not self.is_tied(edge)
        }.values())

    def is_tied(self, edge: Mapping[str, Any]) -> bool:
        """Whether a second producer tied the call of that name on that line."""
        return (edge["src"], edge.get("line"), _callee(edge)) in self.tied

    def owns(self, caller: str, callee: str, module: str) -> bool:
        """Whether ``module``, which the call names, is the repository's: by the
        rule ``io-boundaries`` uses, given every file the survey read, or as one
        of its types, alone (Ruby's ``Cart``) or after such a module
        (``shop.Cart``). Of C's headers, one is enough. A file ``strings`` here
        does not make the standard library's ``strings`` the repository's, nor
        in JavaScript any package of that name: the file must lie beside the caller."""
        if (self.by_id.get(callee, {}).get("meta") or {}).get("ecosystem") == ECOSYSTEM_STDLIB:
            return False
        language = callee.split(":", 1)[0]
        bare = language in _OWN_IMPORTS_ARE_PATHS and "/" not in module and module[:1] != "."

        def first_party(name: str) -> bool:
            if language in ("javascript", "typescript") and self.beside(caller, name):
                return True
            return is_first_party_package(name, self.packages) if bare else is_first_party_module(
                language, name, importer=symbol_path_slot(caller),
                analyzed=self.read, packages=self.packages,
            )

        for spellings in module_hint_disjuncts(module, language):
            for spelling in spellings:
                name = normalize_module_separators(spelling)
                owner, _dot, last = name.rpartition(".")
                if name in self.types or first_party(spelling) or (
                    owner and last in self.types and first_party(owner)
                ):
                    return True
        return False

    def beside(self, caller: str, module: str) -> bool:
        """Whether the survey read another file ``module`` in the caller's folder
        or one above it. The analyzer drops the ``./`` and ``../`` JavaScript
        writes before its own files: ``./logger`` and a package are ``logger``."""
        spelled = analyzed_modules(
            f"javascript:{folder / name}:0-0::file"
            for folder in PurePosixPath(symbol_path_slot(caller) or "").parents
            for name in (module, f"{module}/index")
        )
        return not self.read.isdisjoint(spelled - analyzed_modules([caller]))

    def leaves(self, edge: Mapping[str, Any]) -> bool:
        """Whether the call names a module, and none of the repository's."""
        module = target_module_slot(edge["dst"], edge.get("dst_ref"))
        return (
            bool(module) and module not in _UNRESOLVED_MODULE_PLACEHOLDERS_IO
            and not self.owns(edge["src"], edge["dst"], module)
        )

    def foreign(self, edge: Mapping[str, Any], callee: str) -> bool:
        """Whether the survey bound the call away from ``callee``: to a value of
        the language, to types above the caller's that do not hold it, or outside the repository, to no type ``callee`` overrides a
        method of. A C call's module lists what its file includes and binds nothing."""
        return self.on_builtin(edge) or self.passes_over(edge, callee) or (
            not module_slot_lists_call_site_homes(edge["type"], edge["dst"])
            and not {"candidates", "candidates_values"} & (edge.get("meta") or {}).keys()
            and self.leaves(edge) and not self.may_override(edge, callee)
        )

    def may_override(self, edge: Mapping[str, Any], callee: str) -> bool:
        """Whether the call is on an object of an outside type that the type
        holding ``callee`` extends, directly or not; if on ``self``, of the caller's
        own type too. ``super().run()`` and ``Thread.run(self)`` name one method."""
        meta = edge.get("meta") or {}
        if meta.get("super_receiver") or meta.get("qualifier"):
            return False
        above = _closure({self.holder.get(callee, "")}, self.bases)
        module = target_module_slot(edge["dst"], edge.get("dst_ref")) or ""
        made_on = normalize_module_separators(module).rpartition(".")[2]
        own = None if meta.get("inherited_field_receiver") else meta.get("enclosing_class_id")
        return own in {None, *above} and any(
            made_on == _short_name(i) for i in above
        )

    def passes_over(self, edge: Mapping[str, Any], callee: str) -> bool:
        """Whether the call is on ``super()`` and no type it can go to has the name
        of the one holding ``callee``: those above the caller's type, and those
        above a type that extends it, where Python may find a sibling's method."""
        meta = edge.get("meta") or {}
        own = meta.get("enclosing_class_id")
        if not (meta.get("super_receiver") and own):
            return False
        above = _closure({own, *_closure({own}, self.heirs)}, self.bases) - {own}
        return _short_name(self.holder.get(callee, "")) not in map(_short_name, above)

    def on_builtin(self, edge: Mapping[str, Any]) -> bool:
        """Whether the call is on a value of the language itself and runs nothing
        here: no function has its name, or the language, unlike Kotlin, has no way
        to add one to such a value."""
        meta = edge.get("meta") or {}
        language = meta.get("evidence_lang") or ""
        literal = meta.get("receiver_builtin_value") is True or (
            (stated(meta) or {}).get("kind") == BUILTIN_VALUE)
        if _callee(edge) in self.members:
            return literal and language in _VALUES_ARE_CLOSED
        table = TABLES.get(language)
        return literal or (table is not None and meta.get("receiver_type_hint") in table.builtins)

    def is_container(self, i: str) -> bool:
        """A file or a type, unless making an object runs the type's body."""
        node = self.by_id[i]
        return node["kind"] in self.containers and not runs_when_constructed(node)

    def ends_backward(self, i: str) -> bool:
        return self.roles.get(i) == TEST or self.is_container(i)

    def is_body(self, i: str) -> bool:
        """A body no code here runs: at load, or of a class a test runner makes."""
        node = self.by_id[i]
        return self.is_container(i) or (runs_when_constructed(node) and is_test_symbol(node))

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
            "basis": _basis(step),
            "one_of": step.one_of,
            "resolved_by": list(step.resolved_by),
            "edge_id": step.edge_id,
        }

    def listed(self, rows: Sequence[Any]) -> Row:
        return {"total": len(rows), "shown": list(rows[:self.limit] if self.limit else rows)}


def _closure(start: Iterable[str], links: Mapping[str, set[str]]) -> set[str]:
    """Everything ``links`` lead to from ``start``, at any distance."""
    found: set[str] = set()
    pending = list(start)
    while pending:
        new = links.get(pending.pop(), set()) - found
        found |= new
        pending.extend(new)
    return found


def _short_name(symbol_id: str) -> str:
    """The short name a symbol's id ends in."""
    return member_short_name(symbol_id.rsplit(":", 2)[-2:][0])


def _callee(edge: Mapping[str, Any]) -> str:
    """The short name an unresolved call is written with."""
    name = (edge.get("meta") or {}).get("callee_name") or edge["dst"].rsplit(":", 2)[-2:][0]
    return member_short_name(name)


def build_impact(
    behavior_map: Mapping[str, Any], target_ids: Iterable[str], catalogs_for: CatalogsFor, *,
    max_hops: int, limit: int, first_party_packages: frozenset[str] = frozenset(),
) -> Row:
    """What reaches the targets and what they can reach (module docstring):
    ``targets``, ``tests``, ``other_callers``, ``also_reached_by``,
    ``possible_callers`` and ``effects``. ``catalogs_for`` is asked once, for
    the languages of the forward walk alone."""
    graph = _Map(behavior_map, limit, first_party_packages)
    targets = sorted(set(target_ids), key=graph.place)
    start = list(dict.fromkeys([*targets, *(
        edge["dst"] for edge in graph.edges
        if edge["type"] == "contains" and edge["src"] in targets
        and graph.by_id.get(edge["dst"], {}).get("kind") in CALLABLE_KINDS
    )]))
    return {
        "targets": [graph.node(i) for i in targets],
        **_reached_by(graph, targets, start, max_hops),
        "effects": _effects(graph, start, catalogs_for),
    }


def tests_with_a_path(graph: _Map, languages: Iterable[str | None]) -> int:
    """How many tests have a path into code under test of these languages, by
    the walk the listed tests are found with."""
    families = {call_family(language) for language in languages}
    under_test = [
        node["id"] for node in graph.nodes
        if node["kind"] in CALLABLE_KINDS and not is_test_symbol(node)
        and call_family(node.get("language")) in families
    ]
    walk = nearest(under_test, graph.users, graph.by_id, stop=graph.ends_backward)
    return sum(graph.roles.get(i) == TEST for i in walk.depth)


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
    with_tied_call = tests_with_a_path(graph, {graph.by_id[i].get("language") for i in targets})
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
        {
            **graph.node(i), "steps": walk.depth[i], "role": roles.get(i, "body"),
            "test_code": is_test_symbol(graph.by_id[i]),
        }
        for i in reached
        if roles.get(i) != TEST and (i in roles or graph.is_body(i))
        and (i not in from_tests or from_tests[i] + walk.depth[i] > (listed_to or 0))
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
        "other_callers": graph.listed([
            {**graph.node(i), "relation": step.relation, "basis": _basis(step)}
            for i in untested if i not in roles and not graph.is_body(i)
            for step in [walk.via[i]]
        ]),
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
        if (
            onto not in wanted or caller in walk.depth or caller not in graph.by_id
            or graph.foreign(edge, onto)
        ):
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


def _effects(graph: _Map, start: list[str], catalogs_for: CatalogsFor) -> Row:
    """The forward half: the outside systems on the way, and the unresolved
    calls on the way that may lead to more."""
    by_id, family = graph.by_id, call_family_edge_types()
    outside: Collection[str] = () if any(i in graph.roles for i in start) else graph.roles

    def code_from(origins: Iterable[str]) -> tuple[Walk, set[str]]:
        walk = nearest(origins, graph.used, by_id, stop=graph.is_container, skip=outside)
        return walk, {i for i, d in walk.depth.items() if not d or not graph.is_container(i)}

    walk, on_way = code_from(start)
    open_calls: dict[str, list[Mapping[str, Any]]] = {}
    for edge, callee in graph.open_calls:
        if (
            edge["src"] in on_way and callee not in walk.depth and callee not in outside
            and not graph.foreign(edge, callee)
        ):
            open_calls.setdefault(callee, []).append(edge)
    fits = {id(edge): (edge["src"], edge["dst"]) for edges in open_calls.values() for edge in edges}
    _beyond, behind = code_from(open_calls)

    def languages(ids: Iterable[str]) -> set[str]:
        return {language for i in ids if (language := by_id[i].get("language"))}

    catalogs, unsupported = catalogs_for(languages(on_way | behind))
    raw = [
        edge for edge in graph.edges
        if (edge["src"] in on_way or edge["src"] in behind)
        and (edge["type"] in family or edge["type"] == "module_attr_ref")
    ]
    stamped = _rehydrate_io_boundary_edges(raw)
    boundary_map = compute_boundary_map(stamped, catalogs, nodes_by_id=by_id)

    sites: dict[Site, bool] = {}
    sources: dict[str, set[str]] = {}
    for edge, light in zip(raw, stamped, strict=True):
        src, meta = edge["src"], light.meta or {}
        for boundary in boundaries_of(meta):
            sources.setdefault(boundary, set()).add(src)
            if src in on_way:
                for line in meta.get("call_lines") or [edge.get("line")]:
                    site = boundary, meta["io_primitive"], src, line or 0
                    sites[site] = sites.get(site, True) and (
                        meta.get("evidence_type") == "scip_occurrence_ref")
    rows: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
    for boundary, primitive, src, line in _named_once(sites):
        rows.setdefault((boundary, primitive), []).append(
            (walk.depth[src], graph.place(src), line, src))
    # The nearest first, and a first row of each boundary before a second of any.
    ordered = sorted(rows.items(), key=lambda item: (min(item[1]), item[0]))
    first = {boundary: primitive for (boundary, primitive), _found in reversed(ordered)}
    calls = []
    for (boundary, primitive), found in sorted(
        ordered, key=lambda item: first[item[0][0]] != item[0][1],
    ):
        steps, _place, line, caller = min(found)
        path, at = [], caller
        while at in walk.via:
            path.append(graph.step(walk.via[at]))
            at = walk.via[at].src
        calls.append({
            "boundary": boundary, "primitive": primitive, "caller": graph.node(caller),
            "line": line or None, "steps": steps, "sites": len(found),
            "path": path[::-1],
        })

    here, missing = languages(on_way), languages(on_way) & set(unsupported)
    potential = boundary_map.entries.get("external_potential")
    settled = set(fits.values())
    # The calls into source that was not read, and the library modules of each.
    unread = [
        (pair, chain, names) for chain in (potential.chains if potential else ())
        if chain.io_edge_src in on_way
        and (pair := (chain.io_edge_src, chain.io_edge_dst)) not in settled
        and (names := [name for name in chain.untraced_as if not graph.owns(*pair, name)])
    ]
    settled |= {pair for pair, _chain, _names in unread}
    # A library before a module that comes with the language.
    modules = sorted({
        (chain.dst_ecosystem == ECOSYSTEM_STDLIB, name)
        for _pair, chain, names in unread for name in names
    })
    unmatched = sorted((
        edge for edge, light in zip(raw, stamped, strict=True)
        if edge["src"] in on_way and edge["type"] in family and edge.get("is_resolved") is False
        and (edge["src"], edge["dst"]) not in settled and not boundaries_of(light.meta or {})
        and not graph.is_tied(edge) and not graph.leaves(edge) and not graph.on_builtin(edge)
    ), key=lambda edge: (
        # Last, a name that says little: a ``dict`` or an array has it too.
        _callee(edge) in _BUILTIN_METHODS or "stdlib_member_name" in (edge.get("meta") or {}),
        _nearest_first(graph, walk, edge), _callee(edge),
    ))
    return {
        "status": "found" if calls else "not_checked" if missing and missing == here
        else "none_found",
        "calls": graph.listed(calls),
        "unresolved_calls": len(fits),
        "possible_calls": graph.listed(
            _possible_calls(graph, walk, open_calls, sources, outside, set(unsupported)),
        ),
        "unmatched": {
            "calls": len(unmatched),
            "names": graph.listed(list(dict.fromkeys(map(_callee, unmatched)))),
        },
        "unknown": {
            "calls": len(unread),
            "modules": graph.listed(list(dict.fromkeys(name for _, name in modules))),
        },
        "languages_without_catalogue": sorted(missing),
    }


def _named_once(sites: Mapping[Site, bool]) -> list[Site]:
    """``sites`` with one name per call; the value says that only a type backend
    gives it. The survey holds two edges for a call that the analyzer names as the
    code imports it (``warnings.warn``) and a backend by the module that defines
    it (``_warnings.warn``), and two rows would read as two calls. The imported
    name is kept. Two calls on one line that the analyzer names stay two."""
    def call(site: Site) -> tuple[str, str, int, str]:
        boundary, primitive, caller, line = site
        return boundary, caller, line, member_short_name(primitive)

    imported = {call(site) for site, by_backend in sites.items() if not by_backend}
    return [
        site for site, by_backend in sites.items() if not by_backend or call(site) not in imported
    ]


def _nearest_first(graph: _Map, walk: Walk, edge: Mapping[str, Any]) -> tuple[Any, ...]:
    return walk.depth[edge["src"]], graph.place(edge["src"]), edge.get("line") or 0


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
        first = min(edges, key=lambda edge: _nearest_first(graph, walk, edge))
        reaches = None if graph.by_id[callee].get("language") in unsupported else sorted(
            leads_to[callee])
        order = reaches == [], walk.depth[first["src"]], graph.place(callee)
        rows.append((order, {
            **graph.node(callee), "caller": graph.node(first["src"]),
            "from_line": first.get("line"), "sites": len(edges), "reaches": reaches,
        }))
    return [row for _order, row in sorted(rows, key=lambda item: item[0])]
