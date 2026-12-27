# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/finalize.py
"""ADR-0057 §14: an answered stub leaves the survey's edge list.

A syntax producer's unresolved edge (a stub) stands for every call of one
name in one caller. When a second producer or a granted linker answers such a
call, the stub is not an open question any more, and a reader of ``edges``
that met it there would count the call twice or take it for an unknown
callee. So the answered part is taken out of ``edges`` and kept, marked, in
the survey's ``superseded_stubs`` list:

* every call line answered: the whole stub goes;
* some lines answered: the stub keeps the open lines, unmarked, and a marked
  record that stands for the answered lines goes;
* a stub whose line list is at the cap may stand for lines it does not list,
  so the same-site rule leaves it whole;
* a placeholder node that no edge left in ``edges`` uses goes with its stub.

Nothing is dropped from the survey, and no edge left in ``edges`` carries the
mark.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import hypergumbo_core.cli  # the @register_linker side-effect block (see pass_metadata)

from hypergumbo_core.analyze import registry as _registry_mod
from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_ITEM,
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    as_emitted,
    last_segment,
    register_analyzer,
)
from hypergumbo_core import resolved_by
from hypergumbo_core.arbitration import is_superseded_stub
from hypergumbo_core.finalize import (
    SUPERSEDED_STUB_RANK_FACTOR,
    FinalizeContext,
    _finalize_commit_dicts,
    _finalize_reproducible_runs,
    demote_superseded_stubs,
    finalize,
    retire_answered_stubs,
    without_retired_placeholders,
)
from hypergumbo_core.ir import _CALL_LINES_CAP, Edge, ExternalRef, Span, Symbol
from hypergumbo_core.linkers.registry import LinkerResult, stamp_answered
from hypergumbo_core.limits import Limits
from hypergumbo_core.pass_metadata import PassMetadataLookup


def _noop(repo_root: Any) -> AnalysisResult:  # pragma: no cover - never called
    return AnalysisResult(symbols=[], edges=[], run=None)


@pytest.fixture(autouse=True)
def two_producers():
    saved, saved_flag = dict(_registry_mod._ANALYZER_REGISTRY), _registry_mod._discovered
    _registry_mod._ANALYZER_REGISTRY.clear()
    _registry_mod._discovered = True
    register_analyzer("python", backend="ast", priority=50,
                      merge=MergeAnchor(name_key=last_segment("."), span_role=SPAN_ROLE_ITEM))(_noop)
    register_analyzer("pyscip", backend="scip", emits_origin="scip", priority=45,
                      languages=["python"],
                      merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN))(_noop)
    yield
    _registry_mod._ANALYZER_REGISTRY.clear()
    _registry_mod._ANALYZER_REGISTRY.update(saved)
    _registry_mod._discovered = saved_flag


CALLER = "python:pkg/a.py:1-60:main:function"
OTHER_CALLER = "python:pkg/a.py:70-90:other:function"
WRAP = "python:pkg/b.py:20-30:Result.wrap:method"
STUB = "python:external:0-0:wrap:external_symbol"


def _sym(id_: str, name: str, kind: str, path: str, start: int, end: int) -> Symbol:
    return Symbol(id=id_, name=name, kind=kind, language="python", path=path,
                  span=Span(start, end, 0, 0), origin="python", origin_run_id="r")


def _placeholder() -> Symbol:
    return Symbol(id=STUB, name="wrap", kind="external_symbol", language="python",
                  path="", span=Span(0, 0, 0, 0), origin="boundary_external_symbol_synthesis",
                  origin_run_id="r", meta={"external_boundary": True})


def _symbols(*, placeholder: bool = False) -> list[Symbol]:
    symbols = [
        _sym(CALLER, "main", "function", "pkg/a.py", 1, 60),
        _sym(OTHER_CALLER, "other", "function", "pkg/a.py", 70, 90),
        _sym(WRAP, "Result.wrap", "method", "pkg/b.py", 20, 30),
    ]
    return symbols + [_placeholder()] if placeholder else symbols


def _edge(dst: str, *, origin: list[str], resolved: bool, line: int = 5, src: str = CALLER,
          lines: list[int] | None = None) -> Edge:
    edge = Edge.create(src=src, dst=dst, edge_type="calls", line=line, origin=origin,
                       evidence_type="ast_call_direct", confidence=0.5, origin_run_id="r")
    edge.is_resolved = resolved
    if not resolved:
        edge.dst_ref = ExternalRef(lang="python", module_path="", name="wrap")
    if lines is not None:
        edge.meta = {**(edge.meta or {}), "call_lines": lines}
    edge.rank_score = 0.5
    return edge


def _stub(**kw: Any) -> Edge:
    return _edge(STUB, origin=["python"], resolved=False, **kw)


def _answer(**kw: Any) -> Edge:
    edge = _edge(WRAP, origin=["scip"], resolved=True, **kw)
    edge.resolved_by = resolved_by.SEMANTIC_BACKEND  # as the type backend writes it
    return edge


def _lines(edge: Edge) -> list[int]:
    return (edge.meta or {}).get("call_lines") or [edge.line]


class TestAPartlyAnsweredStubIsSplit:
    """The mark on an edge means every call it stands for was answered."""

    def test_the_stub_keeps_its_open_line_and_carries_no_mark(self) -> None:
        stub, answer = _stub(line=5, lines=[5, 8]), _answer(line=8)
        edges = [stub, answer]
        assert demote_superseded_stubs(_symbols(), edges) == 1

        assert not is_superseded_stub(stub.meta)
        assert stub.line == 5 and "call_lines" not in (stub.meta or {})  # one site: no list
        assert stub.rank_score == 0.5  # an open call keeps its rank

    def test_a_marked_record_stands_for_the_answered_line(self) -> None:
        stub, answer = _stub(line=5, lines=[5, 8]), _answer(line=8)
        edges = [stub, answer]
        demote_superseded_stubs(_symbols(), edges)

        (part,) = [e for e in edges if e is not stub and e is not answer]
        assert part.meta["superseded_by"] == answer.id
        assert part.meta["superseded_by_origin"] == ["scip"]
        assert _lines(part) == [8] and part.line == 8
        assert (part.src, part.dst, part.edge_type) == (stub.src, stub.dst, stub.edge_type)
        assert not part.is_resolved and part.dst_ref == stub.dst_ref
        assert part.rank_score == pytest.approx(0.5 * SUPERSEDED_STUB_RANK_FACTOR)
        assert part.id != stub.id

    def test_when_the_stubs_own_line_is_the_answered_one_it_moves_to_an_open_line(self) -> None:
        stub, answer = _stub(line=5, lines=[5, 8, 9]), _answer(line=5)
        edges = [stub, answer]
        demote_superseded_stubs(_symbols(), edges)

        assert stub.line == 8 and stub.meta["call_lines"] == [8, 9]
        (part,) = [e for e in edges if e is not stub and e is not answer]
        assert _lines(part) == [5]

    def test_several_answered_lines_make_one_record(self) -> None:
        stub = _stub(line=5, lines=[5, 8, 9])
        # one resolved edge that stands for both lines, as a real map holds it
        edges = [stub, _answer(line=5, lines=[5, 9])]
        assert demote_superseded_stubs(_symbols(), edges) == 1

        parts = [e for e in edges if is_superseded_stub(e.meta)]
        assert len(parts) == 1 and _lines(parts[0]) == [5, 9]
        assert _lines(stub) == [8]

    def test_the_two_parts_do_not_share_a_meta_dict(self) -> None:
        stub, answer = _stub(line=5, lines=[5, 8]), _answer(line=8)
        edges = [stub, answer]
        demote_superseded_stubs(_symbols(), edges)
        (part,) = [e for e in edges if e is not stub and e is not answer]
        assert part.meta is not stub.meta

    def test_a_second_run_changes_nothing(self) -> None:
        stub, answer = _stub(line=5, lines=[5, 8]), _answer(line=8)
        edges = [stub, answer]
        demote_superseded_stubs(_symbols(), edges)
        before = [(e.id, e.line, dict(e.meta or {}), e.rank_score) for e in edges]
        assert demote_superseded_stubs(_symbols(), edges) == 0
        assert [(e.id, e.line, dict(e.meta or {}), e.rank_score) for e in edges] == before


class TestAWhollyAnsweredStubIsMarkedWhole:
    def test_every_line_answered_marks_the_stub_itself(self) -> None:
        stub, answer = _stub(line=5, lines=[5, 8]), _answer(line=5, lines=[5, 8])
        edges = [stub, answer]
        assert demote_superseded_stubs(_symbols(), edges) == 1
        assert len(edges) == 2 and stub.meta["superseded_by"] == answer.id
        assert stub.meta["call_lines"] == [5, 8]

    def test_a_linker_that_names_the_stub_answers_all_of_it(self) -> None:
        """Naming a record is answering every call it stood for when the
        linker read it, and the registry writes that down line by line
        (``stamp_answered``); finalize reads the statement."""
        stub = _stub(line=5, lines=[5, 8])
        resolved = _edge(WRAP, origin=["inherited-calls-linker"], resolved=True, line=99)
        resolved.derived_from = [stub.id]
        edges = [stub, resolved]
        stamp_answered(LinkerResult(edges=[resolved]), "inherited-calls-linker", edges)
        assert [entry[0] for entry in stub.meta["answered_lines"]["inherited-calls-linker"]] == [5, 8]
        assert demote_superseded_stubs(_symbols(), edges) == 1
        assert len(edges) == 2 and stub.meta["superseded_by"] == resolved.id


class TestAStubAtTheLineCapIsLeftWhole:
    """Its list holds the lowest lines only: it may stand for lines not listed."""

    def test_one_answered_line_does_not_split_it(self) -> None:
        lines = list(range(1, _CALL_LINES_CAP + 1))
        stub, answer = _stub(line=1, lines=lines), _answer(line=7)
        edges = [stub, answer]
        assert demote_superseded_stubs(_symbols(), edges) == 0
        assert len(edges) == 2 and stub.meta["call_lines"] == lines
        assert not is_superseded_stub(stub.meta)

    def test_every_listed_line_answered_does_not_mark_it(self) -> None:
        lines = list(range(1, _CALL_LINES_CAP + 1))
        stub, answer = _stub(line=1, lines=lines), _answer(line=1, lines=lines)
        edges = [stub, answer]
        assert demote_superseded_stubs(_symbols(), edges) == 0
        assert not is_superseded_stub(stub.meta)

    def test_one_line_under_the_cap_is_split(self) -> None:
        lines = list(range(1, _CALL_LINES_CAP))
        stub, answer = _stub(line=1, lines=lines), _answer(line=7)
        edges = [stub, answer]
        assert demote_superseded_stubs(_symbols(), edges) == 1
        assert 7 not in stub.meta["call_lines"] and len(edges) == 3


class TestRetiring:
    def test_a_marked_stub_leaves_the_edges_and_is_returned(self) -> None:
        stub, answer = _stub(), _answer()
        symbols, edges = _symbols(placeholder=True), [stub, answer]
        demote_superseded_stubs(symbols, edges)

        stubs, placeholders = retire_answered_stubs(symbols, edges)
        assert edges == [answer] and stubs == [stub]
        assert [s.id for s in placeholders] == [STUB]
        assert STUB not in {s.id for s in symbols}

    def test_the_lists_are_changed_in_place(self) -> None:
        stub, answer = _stub(), _answer()
        symbols, edges = _symbols(placeholder=True), [stub, answer]
        same_edges, same_symbols = edges, symbols
        demote_superseded_stubs(symbols, edges)
        retire_answered_stubs(symbols, edges)
        assert same_edges is edges and same_symbols is symbols and len(edges) == 1

    def test_a_placeholder_an_open_stub_still_uses_stays(self) -> None:
        stub, answer = _stub(), _answer()
        open_stub = _stub(src=OTHER_CALLER, line=75)
        symbols, edges = _symbols(placeholder=True), [stub, answer, open_stub]
        demote_superseded_stubs(symbols, edges)

        stubs, placeholders = retire_answered_stubs(symbols, edges)
        assert stubs == [stub] and placeholders == []
        assert edges == [answer, open_stub] and STUB in {s.id for s in symbols}

    def test_the_open_part_of_a_split_stub_stays(self) -> None:
        stub, answer = _stub(line=5, lines=[5, 8]), _answer(line=8)
        symbols, edges = _symbols(placeholder=True), [stub, answer]
        demote_superseded_stubs(symbols, edges)

        stubs, placeholders = retire_answered_stubs(symbols, edges)
        assert edges == [stub, answer] and placeholders == []
        assert len(stubs) == 1 and _lines(stubs[0]) == [8]

    def test_nothing_marked_changes_nothing(self) -> None:
        open_stub = _stub()
        symbols, edges = _symbols(placeholder=True), [open_stub]
        assert retire_answered_stubs(symbols, edges) == ([], [])
        assert edges == [open_stub] and len(symbols) == 4

    def test_a_resolved_edge_is_never_retired(self) -> None:
        answer = _answer()
        answer.meta = {**(answer.meta or {}), "superseded_by": "edge:sha256:x"}
        symbols, edges = _symbols(), [answer]
        assert retire_answered_stubs(symbols, edges) == ([], [])
        assert edges == [answer]

    def test_only_a_placeholder_node_goes_with_its_stub(self) -> None:
        # a stub whose dst is a real node of another kind keeps that node
        stub, answer = _stub(), _answer()
        symbols, edges = _symbols(), [stub, answer]
        symbols.append(_sym(STUB, "wrap", "function", "pkg/z.py", 1, 2))
        stub.meta = {**(stub.meta or {}), "superseded_by": answer.id}
        stubs, placeholders = retire_answered_stubs(symbols, edges)
        assert stubs == [stub] and placeholders == [] and len(symbols) == 4


def _ctx(tmp_path: Path, symbols: list[Symbol], edges: list[Edge]) -> FinalizeContext:
    return FinalizeContext(
        symbols=symbols, edges=edges, usage_contexts=[], analysis_runs=[],
        behavior_map={}, limits=Limits(), repo_root=tmp_path,
        pass_metadata=PassMetadataLookup({}),
    )


class TestTheSurvey:
    def test_no_edge_in_the_edge_list_carries_the_mark(self, tmp_path: Path) -> None:
        symbols, edges = _symbols(placeholder=True), [_stub(), _answer()]
        ctx = _ctx(tmp_path, symbols, edges)
        finalize(ctx)

        listed = list(ctx.behavior_map["edges"])
        assert [e["dst"] for e in listed] == [WRAP]
        assert not any(is_superseded_stub(e.get("meta")) for e in listed)
        assert STUB not in {n["id"] for n in ctx.behavior_map["nodes"]}

    def test_the_answered_stub_and_its_placeholder_are_kept_in_the_side_list(
        self, tmp_path: Path,
    ) -> None:
        stub, answer = _stub(), _answer()
        ctx = _ctx(tmp_path, _symbols(placeholder=True), [stub, answer])
        finalize(ctx)

        side = ctx.behavior_map["superseded_stubs"]
        (kept,) = list(side["edges"])
        assert kept["id"] == stub.id and kept["meta"]["superseded_by"] == answer.id
        assert kept["is_resolved"] is False
        assert [n["id"] for n in side["nodes"]] == [STUB]

    def test_a_partly_answered_stub_is_in_both_with_different_lines(
        self, tmp_path: Path,
    ) -> None:
        ctx = _ctx(tmp_path, _symbols(placeholder=True),
                   [_stub(line=5, lines=[5, 8]), _answer(line=8)])
        finalize(ctx)

        (open_stub,) = [e for e in ctx.behavior_map["edges"] if e["dst"] == STUB]
        assert open_stub["line"] == 5 and "call_lines" not in open_stub["meta"]
        (kept,) = list(ctx.behavior_map["superseded_stubs"]["edges"])
        assert kept["line"] == 8
        assert list(ctx.behavior_map["superseded_stubs"]["nodes"]) == []
        assert STUB in {n["id"] for n in ctx.behavior_map["nodes"]}

    def test_a_survey_with_nothing_answered_has_the_empty_side_list(
        self, tmp_path: Path,
    ) -> None:
        ctx = _ctx(tmp_path, _symbols(placeholder=True), [_stub()])
        finalize(ctx)
        side = ctx.behavior_map["superseded_stubs"]
        assert list(side["edges"]) == [] and list(side["nodes"]) == []
        assert len(list(ctx.behavior_map["edges"])) == 1

    def test_the_retired_records_are_on_the_context(self, tmp_path: Path) -> None:
        stub, answer = _stub(), _answer()
        ctx = _ctx(tmp_path, _symbols(placeholder=True), [stub, answer])
        finalize(ctx)
        assert ctx.retired_stubs == [stub]
        assert [s.id for s in ctx.retired_placeholders] == [STUB]
        assert ctx.edges == [answer]

    def test_the_survey_that_serializes_has_no_integrity_violation(
        self, tmp_path: Path,
    ) -> None:
        ctx = _ctx(tmp_path, _symbols(placeholder=True), [_stub(), _answer()])
        finalize(ctx)
        assert ctx.violations == []

    def test_a_second_finalize_gives_the_same_survey(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, _symbols(placeholder=True), [_stub(), _answer()])
        finalize(ctx)
        first = {
            "edges": list(ctx.behavior_map["edges"]),
            "nodes": list(ctx.behavior_map["nodes"]),
            "side_edges": list(ctx.behavior_map["superseded_stubs"]["edges"]),
            "side_nodes": list(ctx.behavior_map["superseded_stubs"]["nodes"]),
        }
        finalize(ctx)
        assert {
            "edges": list(ctx.behavior_map["edges"]),
            "nodes": list(ctx.behavior_map["nodes"]),
            "side_edges": list(ctx.behavior_map["superseded_stubs"]["edges"]),
            "side_nodes": list(ctx.behavior_map["superseded_stubs"]["nodes"]),
        } == first


class TestTheRetiredRecordsAreSerializedLikeTheRest:
    """Later sub-steps that walk the nodes and edges walk the retired ones too."""

    def test_a_reproducible_survey_renames_their_run_as_well(self, tmp_path: Path) -> None:
        stub, answer = _stub(), _answer()
        symbols = _symbols(placeholder=True)
        ctx = _ctx(tmp_path, symbols, [stub, answer])
        ctx.reproducible = True
        ctx.analysis_runs.append({
            "pass": "python", "execution_id": "r", "run_signature": "sha256:s",
            "repo_fingerprint": None,
        })
        demote_superseded_stubs(ctx.symbols, ctx.edges)
        stubs, placeholders = retire_answered_stubs(ctx.symbols, ctx.edges)
        ctx.retired_stubs.extend(stubs)
        ctx.retired_placeholders.extend(placeholders)
        assert stubs and placeholders  # reach

        _finalize_reproducible_runs(ctx)

        renamed = ctx.analysis_runs[0]["execution_id"]
        assert renamed != "r"
        assert {e.origin_run_id for e in (*ctx.edges, *ctx.retired_stubs)} == {renamed}
        every_node = (*ctx.symbols, *ctx.retired_placeholders)
        assert {s.origin_run_id for s in every_node} == {renamed}

    def test_a_retired_stubs_module_set_is_in_the_table(self, tmp_path: Path) -> None:
        from hypergumbo_core.module_sets import module_slot

        handle = module_slot(["a.h", "b.h"])
        stub, answer = _stub(), _answer()
        stub.dst_ref = ExternalRef(lang="python", module_path=handle, name="wrap")
        ctx = _ctx(tmp_path, _symbols(placeholder=True), [answer])
        ctx.retired_stubs.append(stub)

        _finalize_commit_dicts(ctx)

        assert ctx.behavior_map["module_sets"] == {handle: ["a.h", "b.h"]}


class TestASecondNodeListFollows:
    """The survey command keeps the unranked nodes beside the list finalize is given."""

    def test_the_retired_placeholder_is_left_out_and_the_order_kept(
        self, tmp_path: Path,
    ) -> None:
        ranked = _symbols(placeholder=True)
        unranked = list(reversed(ranked))
        ctx = _ctx(tmp_path, ranked, [_stub(), _answer()])
        finalize(ctx)

        after = without_retired_placeholders(unranked, ctx)
        assert [s.id for s in after] == [WRAP, OTHER_CALLER, CALLER]
        assert len(unranked) == 4  # the caller's list is not changed under it

    def test_with_nothing_retired_the_list_itself_comes_back(self, tmp_path: Path) -> None:
        symbols = _symbols(placeholder=True)
        ctx = _ctx(tmp_path, symbols, [_stub()])
        finalize(ctx)
        assert without_retired_placeholders(symbols, ctx) is symbols
