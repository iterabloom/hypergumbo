# SPDX-License-Identifier: AGPL-3.0-or-later
"""A call the map says the repository answers is no potential external call.

``external_potential`` reports a call into a named module whose source was not
analysed. A C++ call left tied among its own file's overloads is an unresolved
stub whose destination is the usual external placeholder, its module slot the
file's includes; without a rule it reads as one of those calls. Its
``candidates`` say otherwise: every one is a declaration of ONE callable of
the repository, and the call runs one of them
(``candidates.every_site_tied``; ``dead-code-maybe`` and the shared call
resolution read the same lists).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from hypergumbo_core.io_boundary import compute_boundary_map, load_catalog

CALLER = "cpp:src/kws.cc:20-30:Kws..go:method"
STUB_DST = "cpp:module-set-1e95e17c:0-0:run:external_symbol"
RUN_A = "cpp:src/kws.cc:3-4:Kws..run:method"
RUN_B = "cpp:src/kws.cc:5-6:Kws..run:method"
OTHER_RUN = "cpp:src/other.cc:3-4:Other..run:method"


@dataclass
class _Edge:
    src: str
    dst: str
    edge_type: str = "calls"
    meta: dict[str, Any] | None = None
    is_resolved: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


def _method(node_id: str, qualified: str) -> dict[str, Any]:
    return {"id": node_id, "name": qualified, "qualified_name": qualified, "kind": "method",
            "language": "cpp", "path": node_id.split(":")[1], "meta": {},
            "supply_chain": {"tier": 1, "tier_name": "first_party"}}


NODES: dict[str, dict[str, Any]] = {
    STUB_DST: {"id": STUB_DST, "name": "run", "kind": "external_symbol", "language": "cpp",
               "path": "<external>", "meta": {"external_boundary": True},
               "supply_chain": {"tier": 3, "tier_name": "external_dep"}},
    RUN_A: _method(RUN_A, "Kws::run"),
    RUN_B: _method(RUN_B, "Kws::run"),
    OTHER_RUN: _method(OTHER_RUN, "Other::run"),
}


def _potential(meta: dict[str, Any] | None) -> list[str]:
    bmap = compute_boundary_map(
        [_Edge(src=CALLER, dst=STUB_DST, meta=meta)], {"cpp": load_catalog("cpp")},
        nodes_by_id=NODES,
    )
    entry = bmap.entries.get("external_potential")
    return [] if entry is None else [chain.primitive for chain in entry.chains]


def test_control_a_stub_that_states_nothing_is_a_potential_external_call() -> None:
    assert _potential(None) == ["module-set-1e95e17c.run"]


def test_a_call_tied_among_one_callables_overloads_is_not() -> None:
    assert _potential({"candidates": [RUN_A, RUN_B]}) == []


def test_every_call_site_of_the_stub_tied_is_not_either() -> None:
    assert _potential({"candidates_values": [[RUN_A, RUN_B], [RUN_B, RUN_A]]}) == []


def test_control_one_call_site_that_states_no_tie_may_still_leave() -> None:
    """A stub that stands for two call sites, one tied and one that states
    nothing (binaryen's ``Type(...)`` in ``getLeastUpperBound``): the second
    is as unknown as any stub, and dropping the row would be the false
    all-clear."""
    assert _potential({"candidates_values": [[RUN_A, RUN_B], None]}) == [
        "module-set-1e95e17c.run"]


def test_control_candidates_of_two_owners_do_not_say_the_repository_answers() -> None:
    """Which owner is meant was not known: the call may still be the
    library's, so the withholding stays."""
    assert _potential({"candidates": [RUN_A, OTHER_RUN]}) == ["module-set-1e95e17c.run"]
