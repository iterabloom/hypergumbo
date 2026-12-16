# SPDX-License-Identifier: AGPL-3.0-or-later
"""Louvain community detection, deterministic, in the standard library.

WHY WRITE IT. The project depends on no graph library, and the one probe that
used one (WI-rizur, 2026-12-01) measured the reason it must be ours: the same
seeded Louvain on the same graph gave 15 parts in one process and 14 in
another, because the library walked nodes in the order of Python's
per-process string hashing. Here every walk is over SORTED ids, every tie is
broken by the smaller community id, and no random number is drawn, so the
same graph gives the same parts in every process.

THE METHOD (Blondel et al., 2008). Phase one moves each node, in turn, to the
neighbouring community that raises modularity most, until a full pass moves
nothing. Phase two folds each community into one node, with the weights
between communities summed and the weight inside one kept as a self-loop,
and phase one runs again on the folded graph. It stops when phase one moves
nothing. A move needs a STRICTLY positive gain, so a tie keeps the node where
it is and the loop ends.

The answer maps every node to a community number; the numbers follow the
order of each community's smallest node id. Modularity uses resolution 1.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Iterable, Mapping

#: Below this gain a move does not count: float noise is not an improvement.
_EPSILON = 1e-12


def _one_level(
    nodes: list[str], adj: Mapping[str, Mapping[str, float]], total: float,
) -> tuple[dict[str, str], bool]:
    """Phase one: local moves until stable. Returns node -> community, moved?"""
    community = {n: n for n in nodes}
    degree = {n: sum(adj[n].values()) for n in nodes}
    tot = dict(degree)
    moved_any = False
    while True:
        moved = False
        for node in nodes:
            own = community[node]
            links: dict[str, float] = defaultdict(float)
            for other, w in adj[node].items():
                if other != node:
                    links[community[other]] += w
            tot[own] -= degree[node]
            k = degree[node]
            best, best_gain = own, links.get(own, 0.0) - tot[own] * k / (2.0 * total)
            for cand in sorted(links):
                gain = links[cand] - tot[cand] * k / (2.0 * total)
                if gain > best_gain + _EPSILON:
                    best, best_gain = cand, gain
            tot[best] += k
            if best != own:
                community[node] = best
                moved = moved_any = True
        if not moved:
            return community, moved_any


def partition(nodes: Iterable[str], weights: Mapping[tuple[str, str], float]) -> dict[str, int]:
    """Communities of an undirected weighted graph (module docstring).

    ``weights`` keys are unordered pairs; a pair listed twice adds up. A node
    with no edge is its own community.
    """
    ordered = sorted(set(nodes))
    adj: dict[str, dict[str, float]] = {n: {} for n in ordered}
    for (a, b), w in sorted(weights.items()):
        if a not in adj or b not in adj or w <= 0:
            continue
        adj[a][b] = adj[a].get(b, 0.0) + w
        if a != b:
            adj[b][a] = adj[b].get(a, 0.0) + w
    member_of = {n: n for n in ordered}
    total = sum(sum(v.values()) for v in adj.values()) / 2.0
    if total > 0:
        current = ordered
        while True:
            community, moved = _one_level(current, adj, total)
            if not moved:
                break
            for original, node in member_of.items():
                member_of[original] = community[node]
            folded: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
            for a in current:
                for b, w in adj[a].items():
                    folded[community[a]][community[b]] += w
            current = sorted(set(community.values()))
            adj = {c: dict(folded[c]) for c in current}
    labels = sorted(set(member_of.values()), key=lambda c: min(
        n for n, m in member_of.items() if m == c))
    number = {c: i for i, c in enumerate(labels)}
    return {n: number[member_of[n]] for n in ordered}


def modularity(weights: Mapping[tuple[str, str], float], part: Mapping[str, int]) -> float:
    """Newman modularity of ``part`` over the undirected ``weights``."""
    total = 0.0
    inside: dict[int, float] = defaultdict(float)
    degree: dict[int, float] = defaultdict(float)
    for (a, b), w in weights.items():
        if a not in part or b not in part or w <= 0:
            continue
        total += w
        degree[part[a]] += w
        degree[part[b]] += w
        if part[a] == part[b]:
            inside[part[a]] += w
    if total <= 0:
        return 0.0
    return sum(inside[c] / total - (degree[c] / (2.0 * total)) ** 2 for c in degree)
