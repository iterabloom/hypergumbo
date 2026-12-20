# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/compact.py
"""The greedy frontier pick of ``select_by_connectivity`` is the scan's pick.

``select_by_connectivity`` used to score every frontier node at every step
with the scorer ``_reference_score`` below and take the best in sorted id order
with a strict ``>``. It now keeps each node's selected neighbours as nodes
are admitted, holds the nodes whose neighbours sit in one component in a
heap, and scores only the nodes that bridge components afresh. The
selection must be the same, node for node and in order. ``_reference``
below is the scan, kept here as the specification, and random graphs with
many centrality ties check the two against each other in both modes.
"""

from __future__ import annotations

import random

import pytest

from hypergumbo_core.compact import (
    UnionFind,
    _build_adjacency_list,
    select_by_connectivity,
)
from hypergumbo_core.ir import Edge, Span, Symbol


def _symbol(i: int) -> Symbol:
    name = f"f{i:03d}"
    return Symbol(id=f"python:lib/{name}.py:1-9:{name}:function", name=name,
                  kind="function", language="python", path=f"lib/{name}.py",
                  span=Span(1, 9, 0, 0))


def _edge(n: int, src: Symbol, dst: Symbol) -> Edge:
    return Edge(id=f"e{n}", src=src.id, dst=dst.id, edge_type="calls", line=n,
                confidence=0.9, origin="test", origin_run_id="test")


def _reference_score(node_id, selected_ids, uf, outgoing, incoming, centrality):
    """The scan's score of adding ``node_id``, from the adjacency: (component
    growth, edges added, centrality), higher is better. The production
    scorer (``_connectivity_score_of``) is handed the neighbours instead."""
    neighbours = ({d for d in outgoing.get(node_id, set()) if d in selected_ids}
                  | {s for s in incoming.get(node_id, set()) if s in selected_ids})
    roots = {uf.find(n) for n in neighbours}
    if len(roots) == 1:
        growth = 1
    else:
        largest = uf.largest_component_size()
        growth = max(largest, 1 + sum(uf._size[r] for r in roots)) - largest + 1
    return (growth, len(neighbours), centrality.get(node_id, 0))


def _reference(symbols, edges, seed_ids, max_additional, centrality, interleave,
               bridges_per_seed=2):
    """The selection order of the sorted-scan greedy (no ``seed_eligible``)."""
    by_id = {s.id: s for s in symbols}
    outgoing, incoming = _build_adjacency_list(edges)
    seeds = sorted(seed_ids) if isinstance(seed_ids, set) else list(seed_ids)
    selected: set[str] = set()
    order: list[str] = []
    uf = UnionFind([])
    frontier: set[str] = set()

    def admit(node: str) -> None:
        selected.add(node)
        order.append(node)
        uf.add(node)
        for other in outgoing.get(node, set()) | incoming.get(node, set()):
            if other in selected:
                uf.union(node, other)
            elif other in by_id:
                frontier.add(other)
        frontier.discard(node)

    def best(candidates=None):
        best_node, best_score = None, (-1, -1, -1.0)
        for node in sorted(frontier if candidates is None else candidates):
            score = _reference_score(
                node, selected, uf, outgoing, incoming, centrality)
            if score > best_score:
                best_node, best_score = node, score
        return best_node

    unreached = iter(sorted(symbols, key=lambda s: (-centrality.get(s.id, 0), s.id)))

    def next_unreached():
        return next((s.id for s in unreached if s.id not in selected), None)

    if interleave:
        if not seeds and symbols:
            admit(max(symbols, key=lambda s: centrality.get(s.id, 0)).id)
        cursor = 0
        while len(selected) < max_additional:
            progressed, just_seeded = False, None
            while cursor < len(seeds):
                sid = seeds[cursor]
                cursor += 1
                if sid in by_id and sid not in selected:
                    admit(sid)
                    just_seeded, progressed = sid, True
                    break
            for _ in range(bridges_per_seed):
                if len(selected) >= max_additional:
                    break
                pick = None
                if just_seeded is not None and uf.component_size(just_seeded) == 1:
                    pick = best((outgoing.get(just_seeded, set())
                                 | incoming.get(just_seeded, set())) & frontier)
                just_seeded = None
                if pick is None:
                    pick = best()
                if pick is None:
                    break
                admit(pick)
                progressed = True
            if not progressed:
                restart = next_unreached()
                if restart is None:
                    break
                admit(restart)
    else:
        for sid in seeds:
            if sid in by_id and sid not in selected:
                admit(sid)
        if not selected and symbols:
            admit(max(symbols, key=lambda s: centrality.get(s.id, 0)).id)
            max_additional -= 1
        added = 0
        while added < max_additional:
            pick = best() if frontier else next_unreached()
            if pick is None:
                break
            admit(pick)
            added += 1
    return order


def _random_case(rng: random.Random):
    count = rng.randint(2, 60)
    symbols = [_symbol(i) for i in range(count)]
    edges = []
    for n in range(rng.randint(0, count * 3)):
        edges.append(_edge(n, rng.choice(symbols), rng.choice(symbols)))
    # Few distinct values, so ties on centrality are common.
    centrality = {s.id: rng.choice([0.0, 0.1, 0.1, 0.5, 1.0]) for s in symbols}
    seeds = rng.sample([s.id for s in symbols], rng.randint(0, min(5, count)))
    return symbols, edges, centrality, seeds


@pytest.mark.parametrize("interleave", [False, True])
def test_selection_matches_the_sorted_scan(interleave: bool) -> None:
    rng = random.Random(7 if interleave else 11)  # noqa: S311 - reproducible test data
    for _ in range(400):
        symbols, edges, centrality, seeds = _random_case(rng)
        budget = rng.randint(1, len(symbols) + 3)
        seed_arg = seeds if interleave else set(seeds)
        got = select_by_connectivity(
            symbols, edges, seed_arg, budget, centrality=centrality,
            interleave=interleave,
        )
        assert [s.id for s in got.included.symbols] == _reference(
            symbols, edges, seed_arg, budget, centrality, interleave,
        )
