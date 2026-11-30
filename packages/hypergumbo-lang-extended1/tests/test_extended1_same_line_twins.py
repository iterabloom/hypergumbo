# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/d_lang.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/solidity.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/pascal.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/tcl.py
"""Two declarations with one name and one kind on one line get two node ids.

A node id is ``language:path:lines:name:kind``, so two same-name same-kind
declarations on one line (two overloads) held ONE id: the validator reported
it as held by two nodes, an edge could not tell them apart, and the second's
syntax node replaced the first's in ``node_for_symbol`` (WI-jizus). These
analyzers register each symbol with ``FileAnalysis.add_symbol``: the first
keeps the plain id, a later twin carries ``@<its start column>`` (ADR-0036
Ruling 1 as amended). The same checks as the mainstream package's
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
    ("d_lang", "analyze_d", "a.d",
     "void a(){}\nvoid b(){}\nvoid f(){ a(); } void f(int x){ b(); }\n",
     "void a(){}\nvoid b(){}\nvoid f(){ a(); }\nvoid f(int x){ b(); }\n",
     [("f", "function", 3, {"a"}, {"b"})]),
    ("solidity", "analyze_solidity", "a.sol",
     "pragma solidity ^0.8.0;\ncontract C { function a() public {} function b() public {}\n"
     " function f() public { a(); } function f(uint x) public { b(); } }\n",
     "pragma solidity ^0.8.0;\ncontract C { function a() public {} function b() public {}\n"
     " function f() public { a(); }\n function f(uint x) public { b(); } }\n",
     [("C.f", "method", 3, {"C.a"}, {"C.b"})]),
    ("pascal", "analyze_pascal", "a.pas",
     "program P;\nprocedure A; begin end;\nprocedure B; begin end;\n"
     "procedure F; begin A; end; procedure F(x: Integer); begin B; end;\nbegin end.\n",
     "program P;\nprocedure A; begin end;\nprocedure B; begin end;\n"
     "procedure F; begin A; end;\nprocedure F(x: Integer); begin B; end;\nbegin end.\n",
     [("F", "function", 4, {"A"}, {"B"})]),
    # Redefinition on one line: legal, the later one wins at run time.
    ("tcl", "analyze_tcl", "a.tcl",
     "proc a {} {}\nproc b {} {}\nproc f {} { a }; proc f {} { b }\n",
     "proc a {} {}\nproc b {} {}\nproc f {} { a }\nproc f {} { b }\n",
     [("f", "function", 3, {"a"}, {"b"})]),
]


def _analyze(module: str, function: str, root: Path, name: str, text: str):
    root.mkdir(parents=True)
    (root / name).write_text(text)
    mod = importlib.import_module(f"hypergumbo_lang_extended1.{module}")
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
