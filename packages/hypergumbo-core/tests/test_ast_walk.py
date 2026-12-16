# SPDX-License-Identifier: AGPL-3.0-or-later
"""``walk_module``: one ``ast.walk`` of a module, kept while the module lives.

The Python analyzer walked each module's whole tree from about a dozen
helpers, and that re-walking was about half of its time (ADR-0068). Pinned
here: the cached walk yields exactly what ``ast.walk`` yields, in the same
order; a module is walked once however often it is asked for; anything but a
module is walked afresh each time; and the cache lets a module go when
nothing else holds it.
"""
from __future__ import annotations

import ast
import gc

from hypergumbo_core import ast_walk

_SOURCE = "import os\n\n\nclass A:\n    def f(self, x):\n        return [y for y in x if os.path.isfile(y)]\n"


def test_the_walk_is_ast_walks_order_and_is_made_once(monkeypatch) -> None:
    tree = ast.parse(_SOURCE)
    expected = list(ast.walk(tree))
    calls = []
    real = ast.walk

    def counting(node):
        calls.append(node)
        return real(node)

    monkeypatch.setattr(ast_walk.ast, "walk", counting)
    assert list(ast_walk.walk_module(tree)) == expected
    assert list(ast_walk.walk_module(tree)) == expected
    assert calls == [tree]


def test_anything_but_a_module_is_walked_afresh() -> None:
    func = ast.parse(_SOURCE).body[1]
    assert list(ast_walk.walk_module(func)) == list(ast.walk(func))
    assert func not in ast_walk._WALKS


def test_a_module_nothing_else_holds_is_let_go() -> None:
    tree = ast.parse(_SOURCE)
    ast_walk.walk_module(tree)
    before = len(ast_walk._WALKS)
    del tree
    gc.collect()
    assert len(ast_walk._WALKS) == before - 1
