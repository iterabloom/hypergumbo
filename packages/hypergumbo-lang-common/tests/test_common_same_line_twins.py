# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/julia.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/clojure.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/graphql.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/matlab.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/ocaml.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/r_lang.py
"""Two declarations with one name and one kind on one line get two node ids.

A node id is ``language:path:lines:name:kind``, so two same-name same-kind
declarations on one line (two methods of one Julia function, a definition
repeated on one line) held ONE id: the validator reported it as held by two
nodes and an edge could not tell them apart (WI-jizus). Each analyzer runs
``distinguish_same_line_ids`` over a file's symbols before its edge pass:
the first keeps the plain id, a later twin carries ``@<its start column>``
(ADR-0036 Ruling 1 as amended). The same checks as the mainstream package's
``test_same_line_twins.py``: ids, each twin's own calls, and a control on
separate lines whose ids stay plain and whose stable ids, shape ids and
docstrings equal the twins'.
"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from hypergumbo_core.analyze.base import id_with_column

# (analyzer module, function, file, one-line source, the same declarations on
# lines of their own, pairs: (name, kind, line, first's callees, twin's callees)).
_CASES = [
    ("julia", "analyze_julia", "a.jl",
     "a() = 1\nb() = 2\nf(x) = a(); f(x, y) = b()\n",
     "a() = 1\nb() = 2\nf(x) = a()\nf(x, y) = b()\n",
     # ``{"f@12"}``: a short-form definition's own head ``f(x)`` is read as a
     # call to ``f``, resolved by name to the last method (as ``a() = 1``
     # gives ``a`` -> ``a``); that is not a node-id question.
     [("f", "function", 3, {"a", "f@12"}, {"b", "f@12"})]),
    # Redefinition on one line: legal, the later one wins at run time; each is
    # still a declaration with its own body.
    ("clojure", "analyze_clojure", "a.clj",
     "(defn a [] 1)\n(defn b [] 2)\n(defn f [] (a)) (defn f [] (b))\n",
     "(defn a [] 1)\n(defn b [] 2)\n(defn f [] (a))\n(defn f [] (b))\n",
     [("f", "function", 3, {"a"}, {"b"})]),
    ("graphql", "analyze_graphql_files", "a.graphql",
     "type A {a: Int} type A {b: Int}\n",
     "type A {a: Int}\ntype A {b: Int}\n",
     [("A", "type", 1, set(), set())]),
    ("matlab", "analyze_matlab", "a.m",
     "function y = f(x), y = a(x); end, function y = f(x), y = b(x); end\n",
     "function y = f(x), y = a(x); end\nfunction y = f(x), y = b(x); end\n",
     [("f", "function", 1, {"a"}, {"b"})]),
    ("ocaml", "analyze_ocaml", "a.ml",
     "let a x = x\nlet b x = x\nlet f x = a x let f x = b x\n",
     "let a x = x\nlet b x = x\nlet f x = a x\nlet f x = b x\n",
     [("f", "function", 3, {"a"}, {"b"})]),
    ("r_lang", "analyze_r_files", "a.R",
     "a <- function() 1\nb <- function() 2\nf <- function() a(); f <- function() b()\n",
     "a <- function() 1\nb <- function() 2\nf <- function() a()\nf <- function() b()\n",
     [("f", "function", 3, {"a"}, {"b"})]),
]


def _analyze(module: str, function: str, root: Path, name: str, text: str):
    root.mkdir(parents=True)
    (root / name).write_text(text)
    mod = importlib.import_module(f"hypergumbo_lang_common.{module}")
    return getattr(mod, function)(root)


def _in_order(result, name: str, kind: str):
    return sorted((s for s in result.symbols if s.name == name and s.kind == kind),
                  key=lambda s: (s.span.start_line, s.span.start_col))


def _calls_from(result, src: str) -> set[str]:
    return {e.dst.rsplit(":", 2)[1] for e in result.edges
            if e.edge_type == "calls" and e.src == src}


@pytest.mark.parametrize("case", _CASES, ids=[c[0] for c in _CASES])
def test_same_line_twins_get_two_ids_and_their_own_edges(case, tmp_path: Path) -> None:
    module, function, name, text, _apart, pairs = case
    result = _analyze(module, function, tmp_path / "r", name, text)
    for sym_name, kind, line, first_calls, twin_calls in pairs:
        pair = [s for s in _in_order(result, sym_name, kind) if s.span.start_line == line]
        assert len(pair) == 2, [s.id for s in pair]  # reach
        first, twin = pair
        assert "@" not in first.id.rsplit(":", 2)[1]
        assert twin.id == id_with_column(first.id, twin.span.start_col)
        assert _calls_from(result, first.id) == first_calls, sym_name
        assert _calls_from(result, twin.id) == twin_calls, sym_name
    ids = [s.id for s in result.symbols]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("case", _CASES, ids=[c[0] for c in _CASES])
def test_declarations_on_two_lines_are_unchanged(case, tmp_path: Path) -> None:
    module, function, name, text, apart, pairs = case
    one = _analyze(module, function, tmp_path / "one", name, text)
    two = _analyze(module, function, tmp_path / "two", name, apart)
    for sym_name, kind, _line, _f, _t in pairs:
        def facts(syms):
            return [(s.stable_id, s.shape_id, s.docstring) for s in syms]
        assert len(_in_order(two, sym_name, kind)) == 2  # reach
        assert facts(_in_order(one, sym_name, kind)) == facts(_in_order(two, sym_name, kind))
        assert all("@" not in s.id for s in _in_order(two, sym_name, kind))
