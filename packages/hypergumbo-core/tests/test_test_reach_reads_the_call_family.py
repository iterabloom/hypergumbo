# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/reach_by_tests.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/sketch.py
"""A test's reach follows the call family, not ``calls`` alone (WI-bajik).

``hypergumbo test-coverage`` (and jank's "untested", through
``reach_by_tests.tests_reaching``) and the sketch's coverage line walk the
edges :func:`reach_by_tests.walked_by_tests` names: every edge of the call
family (``axis_meta_keys.call_family_edge_types``: ``calls`` and
``instantiates``) plus the walk-only anchor edges. A test that constructs a
class (``Svc()`` in Kotlin, ``new Svc()`` in Java) reaches the class, and
from it the code anchored on the class (default values, property
initializers, ``init`` blocks), as a test that called it did. A walk over
``calls`` alone loses all of that: code a test reaches only by constructing
its class reads as untested.
"""
from __future__ import annotations

from typing import Any

from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core import reach_by_tests
from hypergumbo_core.reach_by_tests import walked_by_tests
from hypergumbo_core.sketch import _estimate_test_coverage


def _node(name: str, kind: str, path: str) -> dict[str, Any]:
    return {"id": f"kotlin:{path}:1-9:{name}:{kind}", "name": name, "kind": kind,
            "language": "kotlin", "path": path}


TEST = _node("SvcTest.testSvc", "method", "src/test/kotlin/p/SvcTest.kt")
SVC = _node("Svc", "class", "src/main/kotlin/p/Svc.kt")
HELPER = _node("initHelper", "function", "src/main/kotlin/p/Help.kt")
OTHER = _node("unrelated", "function", "src/main/kotlin/p/Help.kt")
NODES = [TEST, SVC, HELPER, OTHER]


def _edge(src: dict[str, Any], dst: dict[str, Any], edge_type: str) -> dict[str, Any]:
    return {"src": src["id"], "dst": dst["id"], "type": edge_type, "is_resolved": True}


def test_a_test_that_constructs_reaches_what_the_class_runs() -> None:
    edges = [_edge(TEST, SVC, "instantiates"), _edge(SVC, HELPER, "calls")]
    _tests, _targets, reached = reach_by_tests.tests_reaching(NODES, edges)
    assert reached[HELPER["id"]] == {TEST["id"]}
    # Control: nothing reaches a function no edge leads to, and a
    # ``references`` edge is no call.
    assert not reached[OTHER["id"]]
    _tests, _targets, reached = reach_by_tests.tests_reaching(
        NODES, [*edges, _edge(TEST, OTHER, "references")],
    )
    assert not reached[OTHER["id"]]


def _symbol(node: dict[str, Any]) -> Symbol:
    return Symbol(
        id=node["id"], name=node["name"], kind=node["kind"], language="kotlin", path=node["path"],
        span=Span(start_line=1, end_line=9, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


def test_the_sketch_line_and_test_coverage_read_one_definition() -> None:
    """The sketch's figure and test-coverage's agree on one input, the
    construction included (INV-gifoh)."""
    edges = [_edge(TEST, SVC, "instantiates"), _edge(SVC, HELPER, "calls")]
    typed = [
        Edge.create(src=e["src"], dst=e["dst"], edge_type=e["type"], line=1,
                    origin="test", origin_run_id="test-run", is_resolved=True)
        for e in edges
    ]
    tested, total, _percent = _estimate_test_coverage([_symbol(n) for n in NODES], typed) or (0, 0, 0)
    _tests, targets, reached = reach_by_tests.tests_reaching(NODES, edges)
    assert (tested, total) == (sum(1 for t in targets if reached[t]), len(targets)) == (1, 2)
    # Both shapes of an edge give the same pairs.
    assert sorted(walked_by_tests(NODES, edges)) == sorted(walked_by_tests(
        [_symbol(n) for n in NODES], typed,
    ))
