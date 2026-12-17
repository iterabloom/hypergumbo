# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/c_family.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/dataflow.py
"""The nodes around a node, found by one walk down from the root.

tree-sitter answers ``node.parent`` by such a walk each time, so climbing from
every call of a long chain costs the cube of its length. These tests hold the
one walk (``CFamilyAncestors``), and the line index that carries the nearest
node of interest down with it (``dataflow._build_line_index``), to what a
climb by ``parent`` finds, for every node of trees with damage in them."""
from __future__ import annotations

import pytest
import tree_sitter
import tree_sitter_language_pack as tlp

from hypergumbo_core import dataflow
from hypergumbo_core.analyze.base import iter_tree
from hypergumbo_core.analyze.c_family import (
    CFamilyAncestors,
    _names_of_a_function,
    c_family_around,
    c_family_declares_local,
    c_family_root,
)

_SOURCES = (
    b"namespace n { struct S { void f(int a) { if (a) g(a << h() << 1); } }; }\n",
    b"#if X\nint a = f(;\n#else\nint b\n#endif\nvoid g() { ) } }\n",
    b"",
)


def _climbed(node: tree_sitter.Node) -> list[tree_sitter.Node]:
    found = []
    while (parent := node.parent) is not None:
        found.append(parent)
        node = parent
    return found


@pytest.mark.parametrize("source", _SOURCES)
def test_the_ancestors_are_the_ones_a_climb_finds(source: bytes) -> None:
    root = tlp.get_parser("cpp").parse(source).root_node
    ancestors = CFamilyAncestors(root)
    for node in iter_tree(root):
        climbed = _climbed(node)
        assert ancestors(node) == climbed
        assert list(c_family_around(node)) == climbed == list(c_family_around(node, ancestors))
        assert c_family_root(node) == root


def test_the_last_answer_is_kept() -> None:
    root = tlp.get_parser("cpp").parse(_SOURCES[0]).root_node
    ancestors = CFamilyAncestors(root)
    *_, last = iter_tree(root)
    assert ancestors(last) is ancestors(last)


def test_a_functions_names_are_read_once_for_all_its_calls() -> None:
    source = (
        b"template <int N> void f(int p, T&& q) {\n"
        b"  int a, *b = 0; enum { e1, e2 }; for (auto& x : xs) use(x);\n"
        b"  auto l = [](int inner) { return inner; };\n" + b"  call(1);\n" * 20 + b"}\nint g;\n")
    root = tlp.get_parser("cpp").parse(source).root_node
    calls = [n for n in iter_tree(root) if n.type == "call_expression" and n.text == b"call(1)"]
    _names_of_a_function.cache_clear()
    for call in calls:
        for name in ("N", "p", "q", "a", "b", "e1", "e2", "x", "l", "inner", "g"):
            assert c_family_declares_local(call, name, source, frozenset({"g"}))
        for name in ("call", "f", "xs", "T"):
            assert not c_family_declares_local(call, name, source, frozenset({"g"}))
    assert len(calls) == 20 and _names_of_a_function.cache_info().misses == 1


@pytest.mark.parametrize("source", _SOURCES)
def test_the_line_index_carries_the_nearest_node_of_interest(source: bytes) -> None:
    root = tlp.get_parser("cpp").parse(source).root_node
    wanted = {"binary_expression", "if_statement", "declaration"}
    for node, around in dataflow._build_line_index(root, wanted).values():
        assert around == next((n for n in (node, *_climbed(node)) if n.type in wanted), None)
