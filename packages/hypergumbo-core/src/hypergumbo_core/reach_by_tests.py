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

A target is reached by every test from which it can be reached over the
edges :func:`walked_by_tests` names, the one definition behind
``test-coverage``, ``jank`` and the sketch's coverage line: every edge of the
call family (``axis_meta_keys.call_family_edge_types``: ``calls`` and
``instantiates``; a test that constructs a class reaches it, and from it the
code anchored on the class) plus the walk-only anchor edges (module-level code
and class bodies run with their container, so a test reaches its own module's
and class's: WI-fakuh). This is reachability, not execution: a test that
reaches code through reflection or a dispatch table the graph does not see
leaves it "untested".

:mod:`hypergumbo_core.change_reach` answers another question about the same
tests, for the ``impact`` command: how each one gets to a single function. It
takes :func:`is_test_symbol` from here and walks links of its own (dispatch,
constructors and held functions too, module-level code apart), so its count
for a function can differ from this one.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .anchor_execution import anchor_execution_edges
from .axis_meta_keys import call_family_edge_types
from .paths import is_test_node
from .ranking import compute_transitive_test_coverage

_CALLABLE_KINDS = ("function", "method")


def framework_test_marks(node: Mapping[str, Any]) -> set[str]:
    """The ``test*`` concepts the framework enrichment tagged ``node`` with."""
    meta = node.get("meta") or {}
    marks = set()
    for concept in meta.get("concepts", ()) or ():
        name = concept.get("concept") if isinstance(concept, dict) else None
        if isinstance(name, str) and name.startswith("test"):
            marks.add(name)
    return marks


def has_test_concept(node: Mapping[str, Any]) -> bool:
    """The framework enrichment tagged ``node`` with a ``test*`` concept."""
    return bool(framework_test_marks(node))


def is_test_symbol(node: Mapping[str, Any]) -> bool:
    """A function or method that is a test, by its path or its concepts."""
    return is_test_node(node.get("path", ""), node.get("meta")) or has_test_concept(node)


def _field(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, Mapping) else getattr(obj, key, None)


def walked_by_tests(nodes: Sequence[Any], edges: Sequence[Any]) -> list[tuple[str, str]]:
    """``(src, dst)`` of every edge a test's reach follows: each edge of the
    call family and the anchor edges (``anchor_execution_edges``). Nodes and
    edges as behavior-map dicts or as ``Symbol`` / ``Edge`` objects."""
    family = call_family_edge_types()
    return [
        (_field(edge, "src") or "", _field(edge, "dst") or "")
        for edge in edges
        if (_field(edge, "type") if isinstance(edge, Mapping) else _field(edge, "edge_type"))
        in family
    ] + anchor_execution_edges(list(nodes), list(edges))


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
    call_edges = walked_by_tests(nodes, edges)
    reached = compute_transitive_test_coverage(
        test_ids=test_ids, target_ids=set(targets), call_edges=call_edges,
    )
    return test_ids, targets, reached
