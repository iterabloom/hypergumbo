# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/type_hierarchy.py
"""The type-hierarchy linker's work grows with its input and output, not their square.

The inheritance path a dispatch edge names in ``derived_from`` is read off a
breadth-first walk from the ancestor. The walk does not depend on the
descendant, so it is made once per ancestor (:func:`inheritance_paths_from`),
not once per edge: a base with N children costs N reads, not N x N.

Whether a name is virtual in a class or one of its ancestors (C++'s implicit
virtual) is the same answer for every pair that asks it of one class: the
classes it holds for are the declaring classes and their descendants,
gathered once per name, so a chain of D classes reads each class's
``virtual_members`` once, not D times per pair.

The transitive closure of the parent -> children map reads its queue by
index; the order of each class's descendants is breadth-first, as pinned
below.

A parent method's overrides are the holders of its name whose class is a
descendant, in the index's order. Each name's holders are grouped by class
once, so a name held by thousands of classes is not read in full for each
parent method that has it.

These tests count the reads the walk makes on a wide base, the walks the
linker makes on a deep chain, the ``virtual_members`` it reads there and
the holders of a common name it reads, and check the edges, their order and their
``derived_from`` against the per-edge walk the one walk replaces.
"""

from __future__ import annotations

import pytest

from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers import type_hierarchy
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.linkers.type_hierarchy import (
    close_parent_to_children_transitively,
    inheritance_paths_from,
    link_type_hierarchy,
)


class _CountedMap(dict[str, list[str]]):
    """A one-hop map that counts the children lists read from it."""

    reads = 0

    def get(self, key, default=None):  # type: ignore[no-untyped-def, override]
        type(self).reads += 1
        return super().get(key, default)


def _shortest_path(
    ancestor: str, descendant: str, one_hop: dict[str, list[str]],
    hop_edge: dict[tuple[str, str], str],
) -> list[str]:
    """The per-edge walk: breadth-first from the ancestor until the
    descendant is reached, then up its predecessors."""
    predecessor: dict[str, str] = {}
    frontier, seen = [ancestor], {ancestor}
    while frontier and descendant not in predecessor:
        following: list[str] = []
        for parent in frontier:
            for child in one_hop.get(parent, ()):
                if child not in seen:
                    seen.add(child)
                    predecessor[child] = parent
                    following.append(child)
        frontier = following
    path, node = [], descendant
    while node != ancestor:
        path.append(hop_edge[(predecessor[node], node)])
        node = predecessor[node]
    return path


def _hops(one_hop: dict[str, list[str]]) -> dict[tuple[str, str], str]:
    return {(p, c): f"{p}>{c}" for p, children in one_hop.items() for c in children}


class TestInheritancePathsFrom:
    def test_a_wide_ancestor_is_walked_once_for_all_its_descendants(self) -> None:
        n = 200
        one_hop = _CountedMap({"A": [f"C{i}" for i in range(n)]})
        _CountedMap.reads = 0
        path_to = inheritance_paths_from("A", one_hop, _hops(one_hop))
        assert [path_to(f"C{i}") for i in range(n)] == [[f"A>C{i}"] for i in range(n)]
        assert _CountedMap.reads <= n + 1

    def test_paths_equal_the_per_edge_shortest_path_under_diamonds(self) -> None:
        one_hop = {
            "A": ["B", "C", "D"], "B": ["E", "F"], "C": ["E", "G"], "D": ["G", "H"],
            "E": ["I"], "F": ["I"], "G": ["J"], "H": ["J", "A"], "I": ["K"], "J": ["K"],
        }
        hop_edge = _hops(one_hop)
        for ancestor in one_hop:
            path_to = inheritance_paths_from(ancestor, one_hop, hop_edge)
            for descendant in close_parent_to_children_transitively(one_hop)[ancestor]:
                assert path_to(descendant) == _shortest_path(
                    ancestor, descendant, one_hop, hop_edge,
                )

    def test_an_unreached_class_has_no_path(self) -> None:
        assert inheritance_paths_from("A", {"A": ["B"]}, {("A", "B"): "e"})("Z") == []


def _class(path: str, name: str, virtual: list[str]) -> Symbol:
    return Symbol(
        id=f"cpp:{path}:1-999:{name}:class", name=name, kind="class", language="cpp",
        path=path, span=Span(start_line=1, end_line=999, start_col=0, end_col=1),
        meta={"virtual_members": virtual},
    )


def _method(path: str, owner: str, line: int, name: str) -> Symbol:
    return Symbol(
        id=f"cpp:{path}:{line}-{line}:{owner}::{name}:method", name=f"{owner}::{name}",
        kind="method", language="cpp", path=path,
        span=Span(start_line=line, end_line=line, start_col=2, end_col=40),
        meta={"parameters": [{"name": "a", "type": "int", "default": False}]},
    )


def _extends(child: Symbol, parent: Symbol) -> Edge:
    return Edge.create(
        src=child.id, dst=parent.id, edge_type="extends", line=1, origin="cpp-v1",
        evidence_type="ast_extends", origin_run_id="test",
    )


def _chain(depth: int) -> tuple[list[Symbol], list[Edge]]:
    """``D0 <- D1 <- ... <- D{depth-1}``, each with a virtual ``g`` and a
    non-virtual ``h`` (whose answer is read up the whole chain)."""
    symbols: list[Symbol] = []
    edges: list[Edge] = []
    previous = None
    for i in range(depth):
        cls = _class(f"d{i}.h", f"D{i}", ["g"] if i == 0 else [])
        symbols += [cls, _method(f"d{i}.h", f"D{i}", 2, "g"), _method(f"d{i}.h", f"D{i}", 3, "h")]
        if previous is not None:
            edges.append(_extends(cls, previous))
        previous = cls
    return symbols, edges


def _run(symbols: list[Symbol], edges: list[Edge]) -> list[tuple[str, str, list[str]]]:
    result = link_type_hierarchy(LinkerContext(repo_root="/r", symbols=symbols, edges=edges))
    return [
        (e.src, e.dst, list(e.derived_from or ()))
        for e in result.edges if e.edge_type == "dispatches_to"
    ]


class TestLinkerWalks:
    def test_the_path_walk_is_made_once_per_ancestor(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        made: list[str] = []
        real = type_hierarchy.inheritance_paths_from

        def spy(ancestor_id, one_hop, hop_edge):  # type: ignore[no-untyped-def]
            made.append(ancestor_id)
            return real(ancestor_id, one_hop, hop_edge)

        monkeypatch.setattr(type_hierarchy, "inheritance_paths_from", spy)
        depth = 12
        symbols, edges = _chain(depth)
        drawn = _run(symbols, edges)
        # ``g`` is virtual from D0 down: every ancestor/descendant pair.
        assert len(drawn) == depth * (depth - 1) // 2
        assert len(made) == len(set(made)) <= depth
        # In order: each ancestor's ``g``, then its descendants nearest
        # first; ``derived_from`` names the two methods, then the hops from
        # the descendant's own edge upward (``edges[k]`` is D(k+1) -> Dk).
        g = [s.id for s in symbols if s.name.endswith("::g")]
        assert drawn == [
            (g[i], g[j], [g[i], g[j], *(edges[k].id for k in range(j - 1, i - 1, -1))])
            for i in range(depth) for j in range(i + 1, depth)
        ]

    def test_virtual_in_ancestry_reads_each_class_once_per_name(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reads = {"n": 0}
        real = type_hierarchy._meta_names

        def counted(symbol, key):  # type: ignore[no-untyped-def]
            if key == "virtual_members":
                reads["n"] += 1
            return real(symbol, key)

        monkeypatch.setattr(type_hierarchy, "_meta_names", counted)
        depth = 40
        symbols, edges = _chain(depth)
        drawn = _run(symbols, edges)
        assert len(drawn) == depth * (depth - 1) // 2
        # One read per class (and name), not one per class on each pair's walk.
        assert reads["n"] <= 2 * depth


def test_the_closure_keeps_breadth_first_order() -> None:
    one_hop = {"A": ["B", "C"], "B": ["D", "C"], "C": ["E"], "D": ["A", "F"], "E": []}
    assert close_parent_to_children_transitively(one_hop) == {
        "A": ["B", "C", "D", "E", "F"],
        "B": ["D", "C", "A", "F", "E"],
        "C": ["E"],
        "D": ["A", "F", "B", "C", "E"],
        "E": [],
    }


class _CountedHolders(list):  # type: ignore[type-arg]
    """A name's holders that count the entries read from them."""

    reads = 0

    def __iter__(self):  # type: ignore[no-untyped-def]
        for entry in super().__iter__():
            type(self).reads += 1
            yield entry


def test_the_holders_of_a_common_name_are_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """G base/child pairs all holding ``Init``: each base's overrides are
    found among its own descendants, not by reading all 2G holders."""
    real = type_hierarchy.build_method_index

    def counted(*args, **kwargs):  # type: ignore[no-untyped-def]
        index = real(*args, **kwargs)
        for name, holders in index.methods_by_short_name.items():
            index.methods_by_short_name[name] = _CountedHolders(holders)
        return index

    monkeypatch.setattr(type_hierarchy, "build_method_index", counted)
    pairs = 100
    symbols: list[Symbol] = []
    edges: list[Edge] = []
    expected = []
    for i in range(pairs):
        base, child = _class(f"b{i}.h", f"B{i}", ["Init"]), _class(f"c{i}.h", f"C{i}", [])
        init, override = _method(f"b{i}.h", f"B{i}", 2, "Init"), _method(f"c{i}.h", f"C{i}", 2, "Init")
        symbols += [base, child, init, override]
        edges.append(_extends(child, base))
        expected.append((init.id, override.id, [init.id, override.id, edges[-1].id]))
    _CountedHolders.reads = 0
    assert _run(symbols, edges) == expected
    assert _CountedHolders.reads <= 8 * pairs


def test_overrides_keep_the_order_of_the_holders() -> None:
    """A parent's overrides come in the order the index holds them, which
    is the order of the input symbols, not of the descendants."""
    base = _class("b.h", "Base", ["f"])
    children = [_class(f"c{i}.h", f"C{i}", []) for i in range(4)]
    methods = [_method(f"c{i}.h", f"C{i}", 2, "f") for i in range(4)]
    others = [_class(f"o{i}.h", f"O{i}", []) for i in range(8)]
    other_methods = [_method(f"o{i}.h", f"O{i}", 2, "f") for i in range(8)]
    f = _method("b.h", "Base", 2, "f")
    # Methods listed in the reverse of the children's order.
    symbols = [base, f, *children, *others, *reversed(methods), *other_methods]
    edges = [_extends(c, base) for c in children]
    assert [dst for _, dst, _ in _run(symbols, edges)] == [m.id for m in reversed(methods)]


def test_find_implementing_methods_with_an_index_answers_as_the_linker() -> None:
    base = _class("b.h", "Base", ["f"])
    child, other = _class("c.h", "C", []), _class("o.h", "O", [])
    f, cf, of = (_method(p, o, 2, "f") for p, o in (("b.h", "Base"), ("c.h", "C"), ("o.h", "O")))
    symbols = [base, child, other, f, cf, of]
    names: dict[str, list[str]] = {}
    for s in (base, child, other):
        names.setdefault(s.name, []).append(s.id)
    index = type_hierarchy.build_method_index(
        symbols, names, {s.id: s for s in (base, child, other)},
    )
    found = type_hierarchy.find_implementing_methods(
        f, base, {base.id: [child.id]}, symbols, index=index,
    )
    assert found == [cf]
    assert [dst for _, dst, _ in _run(symbols, [_extends(child, base)])] == [cf.id]
