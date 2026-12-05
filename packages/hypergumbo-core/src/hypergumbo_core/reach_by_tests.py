# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which tests reach which functions, by the static call graph.

One home for the rule ``hypergumbo test-coverage`` reports and ``hypergumbo
jank`` joins as its "untested" column, so the two cannot disagree.

A function or method is a TEST when its path matches a known test-path
heuristic (:func:`hypergumbo_core.paths.is_test_node`) OR the framework
enrichment tagged it with a concept starting ``test`` (``test_function``,
``test_suite``, ``test_fixture``, ...). The second clause catches tests
that live beside the code they test and are found at run time, the
Template-Haskell / QuickCheck ``prop_*`` shape (WI-dulav). A test is never a
target: a function cannot be both the test and the thing under test.

A target is reached by every test from which it can be reached over
``calls`` edges plus the walk-only anchor edges (module-level code and class
bodies run with their container, so a test reaches its own module's and
class's: WI-fakuh). This is reachability, not execution: a test that reaches
code through reflection or a dispatch table the graph does not see leaves it
"untested".
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .anchor_execution import anchor_execution_edges
from .paths import is_test_node
from .ranking import compute_transitive_test_coverage

_CALLABLE_KINDS = ("function", "method")


def has_test_concept(node: Mapping[str, Any]) -> bool:
    """The framework enrichment tagged ``node`` with a ``test*`` concept."""
    meta = node.get("meta") or {}
    for concept in meta.get("concepts", ()) or ():
        name = concept.get("concept") if isinstance(concept, dict) else None
        if isinstance(name, str) and name.startswith("test"):
            return True
    return False


def is_test_symbol(node: Mapping[str, Any]) -> bool:
    """A function or method that is a test, by its path or its concepts."""
    return is_test_node(node.get("path", ""), node.get("meta")) or has_test_concept(node)


def tests_reaching(
    nodes: Sequence[dict[str, Any]], edges: Sequence[Mapping[str, Any]],
) -> tuple[set[str], dict[str, dict[str, Any]], dict[str, set[str]]]:
    """``(test ids, targets by id, tests reaching each target)`` for a behavior map's nodes and edges."""
    test_ids: set[str] = set()
    targets: dict[str, dict[str, Any]] = {}
    for node in nodes:
        if node.get("kind", "") not in _CALLABLE_KINDS:
            continue
        if is_test_symbol(node):
            test_ids.add(node["id"])
        else:
            targets[node["id"]] = node
    call_edges = [
        (edge.get("src", ""), edge.get("dst", ""))
        for edge in edges
        if edge.get("type") == "calls"
    ] + anchor_execution_edges(list(nodes), list(edges))
    reached = compute_transitive_test_coverage(
        test_ids=test_ids, target_ids=set(targets), call_edges=call_edges,
    )
    return test_ids, targets, reached
