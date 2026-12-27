# SPDX-License-Identifier: AGPL-3.0-or-later
"""The site-resolution linker on the recorded ``site_project`` (WI-figag).

The syntax arm is the live ``javascript`` analyzer; the backend is the
committed scip-typescript 0.4.0 recording through this package's
translation; the merge pass runs on both, as in a survey; then the linker.
Every expectation is written from the source of ``site_project``
(``recorded_scip_typescript_0_4_0``). The negative control moves every
occurrence of the index one line down: no token of the syntax arm then
holds what it held, and nothing may be answered.
"""
# covers: packages/hypergumbo-lang-scip-typescript/src/hypergumbo_lang_scip_typescript/translate.py
from __future__ import annotations

from pathlib import Path
from typing import Any, List, Tuple

from hypergumbo_core.analyze.base import populate_kind_stable_ids
from hypergumbo_core.analyze.merge_producers import merge_producer_records
from hypergumbo_core.ir import AnalysisRun, Edge, Symbol
from hypergumbo_core.finalize import demote_superseded_stubs
from hypergumbo_core.linkers.registry import LinkerResult, stamp_answered, stamp_consumed
from hypergumbo_core.linkers.site_resolution import resolve_at_sites
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.sites import SiteTable
from hypergumbo_lang_mainstream.js_ts import analyze_javascript
from hypergumbo_lang_scip_typescript.translate import translate_scip_typescript_to_hg

from recorded_scip_typescript_0_4_0 import (
    SITE_PROJECT_CONSUMED,
    SITE_PROJECT_RESOLVED,
    SITE_PROJECT_UNANSWERED,
    site_project_index_bytes,
    site_project_root,
)

_generated: Any = scip_pb2


def _shifted(data: bytes) -> bytes:
    """The index with every occurrence (and extent) one line further down."""
    index = _generated.Index()
    index.ParseFromString(data)
    for doc in index.documents:
        for occ in doc.occurrences:
            span = list(occ.range)
            span[0] += 1
            if len(span) == 4:
                span[2] += 1
            del occ.range[:]
            occ.range.extend(span)
            if len(occ.enclosing_range) == 4:
                extent = list(occ.enclosing_range)
                extent[0] += 1
                extent[2] += 1
                del occ.enclosing_range[:]
                occ.enclosing_range.extend(extent)
    out: bytes = index.SerializeToString()
    return out


def _linked(data: bytes) -> Tuple[List[Symbol], List[Edge], SiteTable, LinkerResult]:
    root = site_project_root()
    syntax = analyze_javascript(root)
    assert syntax.run is not None
    for symbol in syntax.symbols:
        if Path(symbol.path).is_absolute():
            symbol.path = Path(symbol.path).relative_to(root).as_posix()
        symbol.origin_run_id = symbol.origin_run_id or syntax.run.execution_id
    sites: SiteTable = {}
    scip_symbols, scip_edges = translate_scip_typescript_to_hg(
        data, run_id="scip-run", repo_root=root, sites=sites)
    symbols = list(syntax.symbols) + scip_symbols
    populate_kind_stable_ids(symbols)
    edges = list(syntax.edges) + scip_edges
    merge_producer_records(symbols, edges, [
        {"execution_id": syntax.run.execution_id, "pass": "javascript"},
        {"execution_id": "scip-run", "pass": "scip_typescript"},
    ])
    run = AnalysisRun.create(pass_id="site-resolution-linker", version="test")
    return symbols, edges, sites, resolve_at_sites(edges, symbols, sites, run)


def _name(symbol: Symbol) -> str:
    return symbol.path if symbol.kind == "file" else symbol.name


class TestOnTheRecording:
    def test_the_reach_every_listed_call_is_an_open_stub_with_its_token(self) -> None:
        _, edges, sites, _ = _linked(site_project_index_bytes())
        stubs = {(e.line, e.dst.split(":")[-2]) for e in edges
                 if e.edge_type == "calls" and not e.is_resolved
                 and "callee_token" in (e.meta or {})}
        listed = {(line, callee.rsplit(".", 1)[-1]) for _, _, _, callee, line in SITE_PROJECT_RESOLVED}
        listed |= {(line, callee.rsplit(".", 1)[-1]) for line, _, callee in SITE_PROJECT_CONSUMED}
        listed |= {(line, callee) for line, callee, _ in SITE_PROJECT_UNANSWERED}
        assert listed <= stubs
        assert set(sites) == {"src/app.ts", "src/service.ts"}

    def test_the_resolved_edges(self) -> None:
        symbols, edges, _, result = _linked(site_project_index_bytes())
        by_id = {s.id: s for s in symbols}
        stubs = {e.id: e for e in edges}
        made = sorted(
            (by_id[e.src].path, _name(by_id[e.src]), by_id[e.dst].path, by_id[e.dst].name, e.line)
            for e in result.edges)
        assert made == sorted(SITE_PROJECT_RESOLVED)
        for edge in result.edges:
            (stub_id,) = edge.derived_from
            stub = stubs[stub_id]
            assert not stub.is_resolved and stub.src == edge.src
            assert edge.meta["callee_token"] == stub.meta["callee_token"]
            assert (edge.resolved_by, edge.is_resolved) == ("semantic_backend", True)

    def test_the_consumed_stubs(self) -> None:
        symbols, edges, _, result = _linked(site_project_index_bytes())
        by_id = {s.id: s for s in symbols}
        stubs = {e.id: e for e in edges}
        stated = sorted(
            (stubs[stub].line, by_id[stubs[stub].src].name, by_id[target].name)
            for stub, target in result.consumed)
        assert stated == sorted(SITE_PROJECT_CONSUMED)

    def test_the_unanswered_stubs_are_named_by_nothing(self) -> None:
        _, edges, _, result = _linked(site_project_index_bytes())
        answered = {ref for e in result.edges for ref in e.derived_from}
        answered |= {stub for stub, _ in result.consumed}
        for line, callee, _why in SITE_PROJECT_UNANSWERED:
            (stub,) = [e for e in edges if e.line == line and not e.is_resolved
                       and e.dst.endswith(f":{callee}:unresolved")]
            assert stub.id not in answered, (line, callee)

    def test_the_byte_column_is_what_matched_after_the_emoji(self) -> None:
        """Line 38: the indexer writes ``load`` at UTF-16 column 29, the
        syntax arm at byte 32; the table holds it at 32."""
        _, _, sites, _ = _linked(site_project_index_bytes())
        line = (site_project_root() / "src/app.ts").read_text(encoding="utf-8").splitlines()[37]
        column = len(line[: line.index("load")].encode("utf-8"))
        assert column == 32
        (target,) = sites["src/app.ts"][(38, column)]
        assert target is not None and target.moniker.endswith("Store#load().")


class TestTheGrant:
    def test_every_stub_the_linker_answered_or_consumed_is_demoted_beside_it(self) -> None:
        symbols, edges, _, result = _linked(site_project_index_bytes())
        stamp_consumed(result, "site-resolution-linker", edges)
        stamp_answered(result, "site-resolution-linker", edges)
        graph = edges + result.edges
        demote_superseded_stubs(symbols, graph)
        by_id = {e.id: e for e in graph}
        answered = {ref: edge for edge in result.edges for ref in edge.derived_from}
        assert answered and result.consumed, "the reach: both channels carry stubs"
        for stub_id, edge in answered.items():
            assert by_id[stub_id].meta["superseded_by"] == edge.id
            assert by_id[stub_id].meta["superseded_by_origin"] == ["site-resolution-linker"]
        for stub_id, target in result.consumed:
            held = by_id[by_id[stub_id].meta["superseded_by"]]
            assert (held.src, held.dst, held.is_resolved) == (by_id[stub_id].src, target, True)

    def test_the_control_no_stub_the_linker_left_is_demoted_by_it(self) -> None:
        """The same-site rule may still demote one beside the backend's own
        edge (``run`` on the union, line 26); this pass may not."""
        symbols, edges, _, result = _linked(site_project_index_bytes())
        stamp_consumed(result, "site-resolution-linker", edges)
        stamp_answered(result, "site-resolution-linker", edges)
        graph = edges + result.edges
        demote_superseded_stubs(symbols, graph)
        for line, callee, _why in SITE_PROJECT_UNANSWERED:
            (stub,) = [e for e in graph if e.line == line and not e.is_resolved
                       and e.dst.endswith(f":{callee}:unresolved")]
            origin = (stub.meta or {}).get("superseded_by_origin", [])
            assert "site-resolution-linker" not in origin, (line, callee)


class TestTheNegativeControl:
    def test_the_index_one_line_down_answers_nothing(self) -> None:
        _, _, sites, result = _linked(_shifted(site_project_index_bytes()))
        assert sites, "the control reaches the linker with a table"
        assert (result.edges, result.consumed) == ([], [])
