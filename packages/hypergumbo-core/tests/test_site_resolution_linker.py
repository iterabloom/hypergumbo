# SPDX-License-Identifier: AGPL-3.0-or-later
"""The site-resolution linker, the site table and its channel (WI-figag).

A semantic backend hands over what its index references at each token
(``AnalysisResult.site_references``, built by :mod:`hypergumbo_core.scip.sites`);
the linker answers an unresolved ``calls`` stub at the token its
``callee_token`` names, with the stub's caller, when exactly one occurrence
sits there and it references one callable node. These tests build each case
by hand; the scip-typescript package runs the same code on its recorded
index and the live JavaScript analyzer.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/site_resolution.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/scip/sites.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/all_analyzers.py
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import hypergumbo_core.cli  # linkers register by import side-effect
from hypergumbo_core.analyze.all_analyzers import collect_site_references
from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.ir import AnalysisRun, Edge, Span, Symbol
from hypergumbo_core.linkers.registry import LinkerContext, get_all_linkers
from hypergumbo_core.linkers.site_resolution import (
    PASS_ID,
    link_site_resolution,
    resolve_at_sites,
    site_tokens,
)
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.sites import LibraryTarget, SiteTable, SiteTarget, site_references

_generated: Any = scip_pb2

CALLER = "typescript:src/app.ts:1-9:run:function"
MONIKER = "scip-typescript npm p 1.0.0 src/`lib.ts`/load()."


def _symbol(sid: str, path: str, kind: str, moniker: Optional[str] = None) -> Symbol:
    return Symbol(
        id=sid, name=sid.split(":")[-2], kind=kind, language="typescript", path=path,
        span=Span(1, 9, 0, 0), meta={"scip_symbol": moniker} if moniker else None,
    )


def _stub(*tokens: list[int], line: int = 4, callee: str = "load") -> Edge:
    meta: dict[str, Any] = {"callee_name": callee}
    if len(tokens) == 1:
        meta["callee_token"] = tokens[0]
    elif tokens:
        meta["callee_token_values"] = list(tokens)
    return Edge.create(
        src=CALLER, dst=f"typescript:external:0-0:{callee}:unresolved", edge_type="calls",
        line=line, origin="javascript", origin_run_id="js", evidence_type="ast_call",
        is_resolved=False, meta=meta,
    )


def _symbols(kind: str = "method") -> list[Symbol]:
    return [
        _symbol(CALLER, "src/app.ts", "function"),
        _symbol("typescript:src/lib.ts:3-5:Store.load:method", "src/lib.ts", kind, MONIKER),
    ]


def _table(*refs: Any, at: tuple[int, int] = (5, 10)) -> SiteTable:
    return {"src/app.ts": {at: tuple(refs)}}


_LOAD = SiteTarget(path="src/lib.ts", moniker=MONIKER)


def _run() -> AnalysisRun:
    return AnalysisRun.create(pass_id=PASS_ID, version="test")


class TestTheRule:
    def test_one_reference_to_a_callable_record_resolves_the_stub(self) -> None:
        stub = _stub([5, 10])
        result = resolve_at_sites([stub], _symbols(), _table(_LOAD), _run())
        (edge,) = result.edges
        assert (edge.src, edge.dst, edge.line) == (CALLER, _symbols()[1].id, 4)
        assert edge.derived_from == [stub.id] and edge.is_resolved
        assert (edge.resolved_by, edge.evidence_type) == ("semantic_backend", "scip_occurrence_ref")
        assert edge.meta == {"callee_token": [5, 10]}
        assert result.consumed == []

    def test_two_references_at_the_token_resolve_nothing(self) -> None:
        other = SiteTarget(path="src/lib.ts", moniker=MONIKER.replace("load", "save"))
        assert resolve_at_sites([_stub([5, 10])], _symbols(), _table(_LOAD, other), _run()).edges == []

    def test_a_reference_that_is_no_record_counts(self) -> None:
        """A library or local occurrence beside the record's: two occurrences."""
        assert resolve_at_sites([_stub([5, 10])], _symbols(), _table(_LOAD, None), _run()).edges == []
        assert resolve_at_sites([_stub([5, 10])], _symbols(), _table(None), _run()).edges == []

    def test_a_token_that_names_a_library_member_resolves_nothing(self) -> None:
        """What a token names outside the repository is a module and a name,
        and no node: the merge pass reads it, this pass does not."""
        named = LibraryTarget(module="Store", name="load", run_id="a-backend-run")
        assert resolve_at_sites([_stub([5, 10])], _symbols(), _table(named), _run()).edges == []
        assert resolve_at_sites(
            [_stub([5, 10])], _symbols(), _table(named, _LOAD), _run()).edges == []

    def test_no_occurrence_at_the_token_resolves_nothing(self) -> None:
        """The line alone, or the column one off, is no match."""
        for token in ([5, 11], [6, 10], [4, 10]):
            assert resolve_at_sites([_stub(token)], _symbols(), _table(_LOAD), _run()).edges == []

    def test_a_non_callable_target_resolves_nothing(self) -> None:
        for kind in ("class", "field", "variable", "getter"):
            assert resolve_at_sites(
                [_stub([5, 10])], _symbols(kind), _table(_LOAD), _run()).edges == []

    def test_a_record_no_node_carries_or_several_carry_resolves_nothing(self) -> None:
        assert resolve_at_sites([_stub([5, 10])], _symbols()[:1], _table(_LOAD), _run()).edges == []
        twice = _symbols() + [_symbol("typescript:src/lib.ts:7-9:load:method", "src/lib.ts",
                                      "method", MONIKER)]
        assert resolve_at_sites([_stub([5, 10])], twice, _table(_LOAD), _run()).edges == []

    def test_every_site_must_be_answered(self) -> None:
        table = {"src/app.ts": {(5, 10): (_LOAD,), (8, 2): (None,)}}
        assert resolve_at_sites([_stub([5, 10], [8, 2])], _symbols(), table, _run()).edges == []
        partial = _stub([5, 10], [8, 2])
        partial.meta["callee_token_values"] = [None, [5, 10]]
        assert resolve_at_sites([partial], _symbols(), table, _run()).edges == []

    def test_several_sites_to_one_target_make_one_edge_at_a_token_line(self) -> None:
        table = {"src/app.ts": {(5, 10): (_LOAD,), (8, 2): (_LOAD,)}}
        (edge,) = resolve_at_sites([_stub([5, 10], [8, 2])], _symbols(), table, _run()).edges
        assert edge.line == 5

    def test_a_pair_already_held_is_stated_consumed(self) -> None:
        stub = _stub([5, 10])
        held = Edge.create(src=CALLER, dst=_symbols()[1].id, edge_type="calls", line=9,
                           origin="scip", origin_run_id="s", evidence_type="scip_occurrence_ref",
                           resolved_by="semantic_backend")
        result = resolve_at_sites([stub, held], _symbols(), _table(_LOAD), _run())
        assert result.edges == [] and result.consumed == [(stub.id, _symbols()[1].id)]

    def test_what_is_not_an_open_call_stub_is_not_read(self) -> None:
        reference = _stub([5, 10])
        reference.edge_type = "references"
        consumed = _stub([5, 10])
        consumed.meta["consumed_by"] = {"other": "x"}
        no_token = _stub()
        stranger = _stub([5, 10])
        stranger.src = "typescript:src/other.ts:1-2:f:function"
        result = resolve_at_sites(
            [reference, consumed, no_token, stranger], _symbols(), _table(_LOAD), _run())
        assert (result.edges, result.consumed) == ([], [])

    def test_site_tokens(self) -> None:
        assert site_tokens(_stub([5, 10])) == [(5, 10)]
        assert site_tokens(_stub([5, 10], [8, 2])) == [(5, 10), (8, 2)]
        assert site_tokens(_stub()) is None
        bad = _stub([5, 10])
        bad.meta["callee_token"] = [5, "10"]
        assert site_tokens(bad) is None


class TestTheRegistration:
    def test_without_a_table_the_linker_makes_nothing(self, tmp_path: Path) -> None:
        ctx = LinkerContext(repo_root=tmp_path, symbols=_symbols(), edges=[_stub([5, 10])])
        result = link_site_resolution(ctx)
        assert result.edges == [] and result.run is not None and result.run.pass_id == PASS_ID

    def test_with_a_table_it_answers(self, tmp_path: Path) -> None:
        ctx = LinkerContext(repo_root=tmp_path, symbols=_symbols(), edges=[_stub([5, 10])],
                            site_references=_table(_LOAD))
        (edge,) = link_site_resolution(ctx).edges
        assert edge.origin == [PASS_ID]

    def test_declared_priority_dependencies_and_grant(self) -> None:
        (linker,) = [lk for lk in get_all_linkers() if lk.name == "site-resolution-linker"]
        assert linker.priority == 17
        assert linker.depends_on == [["javascript", "rust"], ["scip_typescript", "rust_analyzer"]]
        assert linker.supersedes_consumed_stub is True


class TestTheChannel:
    def test_no_table_by_default(self, tmp_path: Path) -> None:
        assert AnalysisResult().site_references == {}
        assert LinkerContext(repo_root=tmp_path).site_references == {}

    def test_tables_are_gathered_under_repo_relative_paths(self, tmp_path: Path) -> None:
        first: SiteTable = {"src/a.ts": {(1, 0): (None,)}, str(tmp_path / "b.ts"): {}}
        gathered: SiteTable = {}
        collect_site_references(AnalysisResult(site_references=first), gathered, tmp_path)
        collect_site_references(
            AnalysisResult(site_references={"src/a.ts": {}}), gathered, tmp_path)
        collect_site_references(
            AnalysisResult(skipped=True, site_references={"c.ts": {}}), gathered, tmp_path)
        assert gathered == {"src/a.ts": {(1, 0): (None,)}, "b.ts": {}}


def _occurrence(doc: Any, symbol: str, span: list[int], roles: int = 0) -> None:
    occ = doc.occurrences.add()
    occ.symbol = symbol
    occ.range.extend(span)
    occ.symbol_roles = roles


class TestTheSiteTable:
    def test_every_occurrence_is_kept_at_its_token(self) -> None:
        doc = _generated.Document()
        doc.relative_path = "src/app.ts"
        _occurrence(doc, MONIKER, [4, 10, 14])
        _occurrence(doc, "scip-typescript npm typescript 5.9.3 lib/`lib.es5.d.ts`/Array#map().",
                    [4, 10, 13])
        _occurrence(doc, "local 3", [6, 2, 3])
        _occurrence(doc, MONIKER, [7, 0, 4], roles=1)
        _occurrence(doc, MONIKER, [8, 0, 2, 1])
        _occurrence(doc, MONIKER, [9, 1])  # a malformed range is no site
        index = _generated.Index()
        index.documents.append(doc)
        record = _symbols()[1]

        def record_of(moniker: str, document: str) -> Optional[Symbol]:
            assert document == "src/app.ts"
            return record if moniker == MONIKER else None

        table = site_references(index, record_of=record_of,
                                site_position=lambda d, line, col: (line + 1, col * 2))
        assert table == {"src/app.ts": {
            (5, 20): (_LOAD, None),
            (7, 4): (None,),
            (8, 0): (None,),
            (9, 0): (_LOAD,),
        }}

    def test_what_a_token_names_outside_the_repository_is_asked_once_per_token(self) -> None:
        """``library_of`` is given every symbol at a token that names no
        record, and its one answer is the entry of each of them. The record's
        own entry, a local's and a Definition's are not its to name."""
        push = "scip-typescript npm typescript 5.9.3 lib/`lib.es5.d.ts`/Array#push()."
        push_too = "scip-typescript npm typescript 5.9.3 lib/`lib.es2015.core.d.ts`/Array#push()."
        doc = _generated.Document()
        doc.relative_path = "src/app.ts"
        _occurrence(doc, push, [4, 10, 14])
        _occurrence(doc, push_too, [4, 10, 14])
        _occurrence(doc, MONIKER, [5, 3, 7])
        _occurrence(doc, push, [5, 3, 7])
        _occurrence(doc, "unnamed", [6, 0, 2])
        _occurrence(doc, "local 3", [7, 2, 3])
        _occurrence(doc, push, [8, 0, 4], roles=1)
        index = _generated.Index()
        index.documents.append(doc)
        record = _symbols()[1]
        asked: list[tuple[str, tuple[int, int], list[str]]] = []
        named = LibraryTarget(module="Array", name="push", run_id="a-backend-run")

        def library_of(document: str, token: tuple[int, int], symbols: Any) -> Optional[LibraryTarget]:
            asked.append((document, token, list(symbols)))
            return None if "unnamed" in symbols else named

        table = site_references(
            index, record_of=lambda moniker, _document: record if moniker == MONIKER else None,
            site_position=lambda d, line, col: (line + 1, col), library_of=library_of)
        assert asked == [
            ("src/app.ts", (5, 10), [push, push_too]),
            ("src/app.ts", (6, 3), [push]),
            ("src/app.ts", (7, 0), ["unnamed"]),
        ]
        assert table == {"src/app.ts": {
            (5, 10): (named, named),
            (6, 3): (_LOAD, named),
            (7, 0): (None,),
            (8, 2): (None,),
            (9, 0): (None,),
        }}
