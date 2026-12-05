# SPDX-License-Identifier: AGPL-3.0-or-later
"""A type's heritage on the recorded ``heritage_project``: one edge per token.

scip-typescript reports ``class MyService implements IService`` twice: as a
Relationship (``implements``, no position) and as an Occurrence of
``IService`` inside the class (a ``references`` edge). It writes the same
Relationship for ``extends Base``, and none for an interface's ``extends``. And each method
implementing a method is one Relationship flagged ``is_implementation`` and
``is_reference``. The syntax arm is the live ``javascript`` analyzer, the
backend the committed scip-typescript 0.4.0 recording through this package's
translation, merged as in a survey. Every expectation is written from the
source of ``heritage_project`` (``recorded_scip_typescript_0_4_0``).
"""
# covers: packages/hypergumbo-lang-scip-typescript/src/hypergumbo_lang_scip_typescript/translate.py
from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

from hypergumbo_core.analyze.base import populate_kind_stable_ids
from hypergumbo_core.analyze.merge_producers import merge_producer_records
from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_lang_mainstream.js_ts import analyze_javascript
from hypergumbo_lang_scip_typescript.translate import translate_scip_typescript_to_hg

from recorded_scip_typescript_0_4_0 import (
    HERITAGE_PROJECT_EXTENDS,
    HERITAGE_PROJECT_IMPLEMENTS,
    HERITAGE_PROJECT_OVERRIDES,
    HERITAGE_PROJECT_REFERENCES,
    heritage_project_index_bytes,
    heritage_project_root,
)


def _merged() -> Tuple[List[Symbol], List[Edge]]:
    root = heritage_project_root()
    syntax = analyze_javascript(root)
    assert syntax.run is not None
    for symbol in syntax.symbols:
        if Path(symbol.path).is_absolute():
            symbol.path = Path(symbol.path).relative_to(root).as_posix()
        symbol.origin_run_id = symbol.origin_run_id or syntax.run.execution_id
    scip_symbols, scip_edges = translate_scip_typescript_to_hg(
        heritage_project_index_bytes(), run_id="scip-run", repo_root=root)
    symbols = list(syntax.symbols) + scip_symbols
    populate_kind_stable_ids(symbols)
    edges = list(syntax.edges) + scip_edges
    merge_producer_records(symbols, edges, [
        {"execution_id": syntax.run.execution_id, "pass": "javascript"},
        {"execution_id": "scip-run", "pass": "scip_typescript"},
    ])
    return symbols, edges


def _named(symbols: List[Symbol], edges: List[Edge], edge_type: str) -> List[Tuple[str, str, int]]:
    by_id = {s.id: s for s in symbols}
    return sorted(
        (by_id[e.src].name, by_id[e.dst].name, e.line) for e in edges
        if e.edge_type == edge_type and e.src in by_id and e.dst in by_id
        and "scip" in e.origin
    )


class TestTheHeritageOfATypeIsOneEdge:
    def test_each_heritage_token_is_one_implements_edge_on_the_name_line(self) -> None:
        symbols, edges = _merged()
        assert _named(symbols, edges, "implements") == [
            (src, dst, line) for src, _t, dst, line in HERITAGE_PROJECT_IMPLEMENTS
        ]

    def test_a_class_extending_a_class_and_an_interface_extending_one_are_extends(
        self,
    ) -> None:
        """The compiler writes ``is_implementation`` for ``class MyService
        extends Base`` too, and nothing for ``interface IDerived extends
        IBase``: both are ``extends``, one edge each with the syntax arm's."""
        symbols, edges = _merged()
        assert _named(symbols, edges, "extends") == [
            (src, dst, line) for src, _t, dst, line in HERITAGE_PROJECT_EXTENDS
        ]
        by_id = {s.id: s for s in symbols}
        for src, _t, dst, _line in HERITAGE_PROJECT_EXTENDS:
            between = [e for e in edges if by_id.get(e.src) is not None
                       and by_id[e.src].name == src and by_id.get(e.dst) is not None
                       and by_id[e.dst].name == dst]
            assert [e.edge_type for e in between] == ["extends"], (src, dst)
            assert sorted(between[0].origin) == ["javascript", "scip"]
            assert "call_lines" not in (between[0].meta or {})

    def test_the_header_on_one_line_is_the_corpus_shape(self) -> None:
        """``class Single implements IService {``: exactly one edge between the
        two, ``implements``, at the class's line, the syntax arm's own."""
        symbols, edges = _merged()
        by_id = {s.id: s for s in symbols}
        between = [e for e in edges
                   if by_id.get(e.src) is not None and by_id[e.src].name == "Single"
                   and by_id.get(e.dst) is not None and by_id[e.dst].name == "IService"]
        assert [(e.edge_type, e.line) for e in between] == [("implements", 19)]
        assert sorted(between[0].origin) == ["javascript", "scip"]

    def test_a_header_over_three_lines_is_one_site_after_the_merge(self) -> None:
        """The two producers' edges are one site: no ``call_lines`` (the line-0
        placeholder, or the token's line 27, would be a second)."""
        symbols, edges = _merged()
        by_id = {s.id: s for s in symbols}
        [edge] = [e for e in edges if e.edge_type == "implements"
                  and by_id[e.src].name == "MyService" and by_id[e.dst].name == "IService"]
        assert sorted(edge.origin) == ["javascript", "scip"]
        assert edge.line == 25 and "call_lines" not in (edge.meta or {})

    def test_the_references_that_stay(self) -> None:
        """A method naming the interface stays a ``references``; a field's type is none."""
        symbols, edges = _merged()
        to_types = [(s, d, line) for s, d, line in _named(symbols, edges, "references")
                    if d in {"IBase", "IService", "IDerived", "Base"}]
        assert to_types == HERITAGE_PROJECT_REFERENCES


class TestAMethodImplementingAMethodOverridesIt:
    def test_the_overrides(self) -> None:
        symbols, edges = _merged()
        assert _named(symbols, edges, "overrides") == [
            (src, dst, 0) for src, dst in HERITAGE_PROJECT_OVERRIDES
        ]

    def test_no_method_references_the_method_it_overrides(self) -> None:
        """The Relationship's ``is_reference`` is a Find-references hint."""
        symbols, edges = _merged()
        overridden = set(HERITAGE_PROJECT_OVERRIDES)
        assert not [(s, d) for s, d, _l in _named(symbols, edges, "references")
                    if (s, d) in overridden]

    def test_the_delegating_calls_stay_calls(self) -> None:
        """``super.run()`` (line 32) and ``this.inner.run()`` (line 33) in the
        overriding ``run`` are calls of the methods it overrides."""
        symbols, edges = _merged()
        calls = _named(symbols, edges, "calls")
        assert ("MyService.run", "Base.run", 32) in calls
        assert ("MyService.run", "IService.run", 33) in calls
