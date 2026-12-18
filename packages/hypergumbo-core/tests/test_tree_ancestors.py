# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/base.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/dataflow.py
"""The nodes around a node, found by one walk down from the root.

tree-sitter answers ``node.parent`` (and ``prev_named_sibling``, which asks
for the parent) by a walk down from the root each time, so a climb costs the
square of the depth, and one from every node of a nest written on one line
(callbacks in callbacks, a minified bundle, an ``else if`` ladder) the cube.
These tests hold the shared helpers that no longer climb (``tree_ancestors``
and its cache ``TreeAncestors``,
``ancestor_labels`` given ``around``, ``populate_docstrings_from_tree``, the
dataflow line index) to what a climb finds, on every node of ordinary,
damaged and empty trees."""
from __future__ import annotations

from typing import Any, Optional

import pytest
import tree_sitter
import tree_sitter_language_pack as tlp

from hypergumbo_core import dataflow
from hypergumbo_core.analyze import base
from hypergumbo_core.analyze.base import (
    ancestor_labels,
    extract_doc_comment,
    iter_tree,
    populate_docstrings_from_tree,
    tree_ancestors,
)
from hypergumbo_core.ir import Span, Symbol

_SOURCES = (
    ("javascript", b"// a\nfunction f(a) { /* b */ g(function () { h(a, [1, {k: () => 2}]); }); }\n"
                   b"class C { /** m */ m() { if (x) y(); else if (z) w(); } }\n"),
    ("javascript", b"g(function(){" * 40 + b"/* in */ h();" + b"});" * 40 + b"\n"),
    ("javascript", b"function ( { ] ) => } class { m( \n// x\nvar = ;\n"),
    ("typescript", b"namespace N { // c\n export class K<T> { f(a: T): T { return a; } } }\n"),
    ("python", b"def f():\n    # c\n    def g(): pass\n    return [x for x in y if (lambda: z)()]\n"),
    ("javascript", b""),
)


def _tree(lang: str, source: bytes) -> tree_sitter.Node:
    return tlp.get_parser(lang).parse(source).root_node


def _climbed(node: tree_sitter.Node) -> list[tree_sitter.Node]:
    found = []
    while (parent := node.parent) is not None:
        found.append(parent)
        node = parent
    return found


@pytest.mark.parametrize(("lang", "source"), _SOURCES)
def test_the_ancestors_are_the_ones_a_climb_finds(lang: str, source: bytes) -> None:
    root = _tree(lang, source)
    for node in iter_tree(root):
        assert tree_ancestors(root, node) == _climbed(node)


@pytest.mark.parametrize(("lang", "source"), _SOURCES)
def test_labels_from_the_ancestors_are_the_labels_a_climb_finds(lang: str, source: bytes) -> None:
    root = _tree(lang, source)

    def label(n: tree_sitter.Node) -> Optional[str]:
        return n.type if n.is_named and n.type != "program" else None

    for node in iter_tree(root):
        assert (ancestor_labels(node, label, tree_ancestors(root, node))
                == ancestor_labels(node, label))


@pytest.mark.parametrize(("lang", "source"), _SOURCES)
def test_a_previous_sibling_read_from_the_parent_is_the_one_tree_sitter_gives(
    lang: str, source: bytes,
) -> None:
    root = _tree(lang, source)
    positions: dict[int, dict[int, int]] = {}
    for node in iter_tree(root):
        parent = node.parent
        if node.is_named:
            assert base._previous_named(node, parent, positions) == node.prev_named_sibling


def _docstrings_by_climbing(root: tree_sitter.Node, source: bytes, symbols: list[Symbol]) -> None:
    """``populate_docstrings_from_tree`` as it was written with climbs: the
    reference the one-walk version is held to."""
    for sym in symbols:
        start = (sym.span.start_line - 1, sym.span.start_col)
        node = root.named_descendant_for_point_range(start, start)
        while True:
            refined = next((c for c in node.named_children if c.start_point == start), None)
            if refined is None:
                break
            node = refined
        candidate: Any = node
        while candidate is not None:
            doc = extract_doc_comment(candidate, source, name=sym.name)
            if doc is not None:
                sym.docstring = doc
                break
            parent = candidate.parent
            if parent is None or parent.start_point[0] != start[0]:
                break
            candidate = parent


def _symbols_at_every_named_node(root: tree_sitter.Node) -> list[Symbol]:
    return [
        Symbol(id=f"s{i}", name=f"n{i}", kind="function", language="javascript", path="a",
               span=Span(n.start_point[0] + 1, n.end_point[0] + 1, n.start_point[1], n.end_point[1]))
        for i, n in enumerate(iter_tree(root)) if n.is_named
    ]


@pytest.mark.parametrize(("lang", "source"), _SOURCES)
def test_docstrings_are_the_ones_a_climb_finds(lang: str, source: bytes) -> None:
    root = _tree(lang, source)
    walked, climbed = _symbols_at_every_named_node(root), _symbols_at_every_named_node(root)
    populate_docstrings_from_tree(root, source, walked)
    _docstrings_by_climbing(root, source, climbed)
    assert [s.docstring for s in walked] == [s.docstring for s in climbed]
    assert any(s.docstring for s in walked) or (b"/*" not in source and b"#" not in source)


def test_docstrings_given_a_subtree_still_walk_from_the_root() -> None:
    lang, source = _SOURCES[1]
    root = _tree(lang, source)
    inner = next(n for n in iter_tree(root) if n.type == "statement_block")
    walked, climbed = _symbols_at_every_named_node(root), _symbols_at_every_named_node(root)
    populate_docstrings_from_tree(inner, source, walked)
    _docstrings_by_climbing(root, source, climbed)
    assert [s.docstring for s in walked] == [s.docstring for s in climbed]
    assert "in" in [s.docstring for s in walked]


@pytest.mark.parametrize(("lang", "source"), _SOURCES)
def test_the_line_index_keeps_the_nearest_ancestor_a_climb_finds(lang: str, source: bytes) -> None:
    root = _tree(lang, source)
    types = frozenset({"call_expression", "call", "assignment", "variable_declarator", "pair"})
    for node, nearest in dataflow._build_line_index(root, types).values():
        climbed = next((n for n in [node, *_climbed(node)] if n.type in types), None)
        assert nearest == climbed


@pytest.mark.parametrize("kept", [1, 4])
def test_kept_answers_are_the_walks_answers_and_no_more_are_kept(kept: int) -> None:
    lang, source = _SOURCES[0]
    root = _tree(lang, source)
    ancestors = base.TreeAncestors(root, kept)
    for node in iter_tree(root):
        assert ancestors(node) == _climbed(node)
        assert ancestors(node) is ancestors(node)
        assert len(ancestors._kept) <= kept
