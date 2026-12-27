# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/finalize.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/ir.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/registry.py
"""A pass states which call lines of a stub it answered; finalize splits on that.

The stubs of one name in one caller are folded into one record after the
linkers ran, and the record keeps the first stub's id. A pass that answered
the call on one line and left another open then looks, to a reader of the
folded record, as if it had answered all of it: the record was marked and
retired whole, and the open call left the edge list. The registry now writes
down what each pass answered while the stub is still the record the pass
read (``meta["answered_lines"]``: the line, and the answering edge's source,
target and type), the fold unions the statements, and
finalize marks or splits on them and infers nothing (ADR-0057 section 14.1;
owner's ruling, 2026-12-27).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import ir
from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.arbitration import BUILTIN_POLICY
from hypergumbo_core.finalize import (
    _demote_stubs_a_pass_answered,
    _passes_that_may_supersede,
    demote_superseded_stubs,
    retire_answered_stubs,
)
from hypergumbo_core.ir import Edge, deduplicate_edges
from hypergumbo_core.linkers import registry
from hypergumbo_core.linkers.registry import (
    LinkerContext,
    LinkerResult,
    RegisteredLinker,
    stamp_answered,
)

SRC = "sym:run"
KEY = "answered_lines"


def _granted() -> str:
    from hypergumbo_core.pass_metadata import _resolve_linker_pass_id

    (linker,) = [lk for lk in registry.get_all_linkers() if lk.name == "inherited-calls-linker"]
    pass_id = _resolve_linker_pass_id(linker)
    assert pass_id in _passes_that_may_supersede()
    return pass_id


def _stub(line: int, callee: str = "put") -> Edge:
    return make_unresolved_edge(
        lang="python", src_id=SRC, callee_name=callee, line=line,
        pass_id="test-pass", run_id="test-run", module_hint="external",
    )


def _resolved(dst: str, line: int, *, edge_type: str = "calls", origin: str = "a-linker",
              derived_from: "list[str] | None" = None, resolved: bool = True) -> Edge:
    return Edge.create(
        src=SRC, dst=dst, edge_type=edge_type, line=line, origin=origin,
        origin_run_id="r", evidence_type="ast_call", is_resolved=resolved,
        derived_from=derived_from,
    )


def _one(dst: str, edge_type: "str | None" = "calls") -> "list[object]":
    """The rest of an entry after its line: the answering edge."""
    return [SRC, dst, edge_type]


def test_the_key_has_one_spelling() -> None:
    """Two writers spell it as a literal for the meta-key gate's sake
    (``registry.stamp_answered``, ``finalize._stand_for_lines``)."""
    assert ir.ANSWERED_LINES_KEY == KEY


# --- the registry's statement ------------------------------------------------


def test_a_named_stub_and_a_consumed_stub_are_stated_with_line_and_answer() -> None:
    named, consumed, untouched = _stub(5), _stub(6), _stub(7)
    shared = named.meta
    answer = _resolved("sym:S.a", 5, derived_from=[named.id, "sym:S"])
    result = LinkerResult(edges=[answer], consumed=[(consumed.id, "sym:S.b")])
    stamp_answered(result, "pass-a", [named, consumed, untouched])
    # Named by an edge: that edge, by source, target and type.
    assert named.meta[KEY] == {"pass-a": [[5, *_one("sym:S.a")]]}
    # Stated consumed: the stub's own source, the target, and no type.
    assert consumed.meta[KEY] == {"pass-a": [[6, *_one("sym:S.b", None)]]}
    assert KEY not in untouched.meta and KEY not in (answer.meta or {})
    # Copy-on-write: a meta dict shared with another record is not changed.
    assert shared is not None and KEY not in shared


def test_the_answer_is_the_edge_that_names_the_stub_whatever_its_source_and_type() -> None:
    """A build target's ``defines_target`` stub is answered by a ``calls``
    edge, a module's by an edge from another node: the statement holds the
    answering edge's own three fields."""
    stub = _stub(2)
    answer = Edge.create(
        src="sym:other", dst="sym:main", edge_type="module_exports", line=9, origin="a-linker",
        origin_run_id="r", evidence_type="ast_call", derived_from=["sym:other", stub.id],
    )
    stamp_answered(LinkerResult(edges=[answer]), "pass-a", [stub])
    assert stub.meta[KEY] == {"pass-a": [[2, "sym:other", "sym:main", "module_exports"]]}


def test_a_record_of_several_lines_is_stated_at_each_and_a_second_statement_adds() -> None:
    stub = _stub(3)
    stub.meta = {**(stub.meta or {}), "call_lines": [3, 4]}
    stamp_answered(LinkerResult(consumed=[(stub.id, "sym:S.b")]), "pass-a", [stub])
    stamp_answered(
        LinkerResult(edges=[_resolved("sym:S.b", 3, derived_from=[stub.id])]), "pass-a", [stub])
    stamp_answered(LinkerResult(consumed=[(stub.id, "sym:S.a")]), "pass-b", [stub])
    assert stub.meta[KEY] == {
        # One order: line, then the answer; an answer with no type first.
        "pass-a": [[3, *_one("sym:S.b", None)], [3, *_one("sym:S.b")],
                   [4, *_one("sym:S.b", None)], [4, *_one("sym:S.b")]],
        "pass-b": [[3, *_one("sym:S.a", None)], [4, *_one("sym:S.a", None)]],
    }


def test_an_edge_of_the_result_itself_is_stated_and_what_names_no_edge_states_nothing() -> None:
    stub = _stub(5)
    before = stub.meta
    own = _resolved("sym:ext", 8, resolved=False)
    result = LinkerResult(
        edges=[own, _resolved("sym:S.a", 8, derived_from=[own.id, "sym:S"]), _resolved("sym:S.a", 5)],
        consumed=[("edge:absent", "sym:S.a")],
    )
    stamp_answered(result, "pass-a", [stub])
    assert stub.meta is before
    assert own.meta[KEY] == {"pass-a": [[8, *_one("sym:S.a")]]}
    stamp_answered(LinkerResult(), "pass-a", [stub])
    assert stub.meta is before


def test_the_run_loop_states_a_granted_pass_s_answer_and_no_other_s(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``run_all_linkers`` applies the statement after a linker returned, and
    only for a pass that may supersede: finalize reads no other pass's."""
    first, second = _stub(5, "a"), _stub(6, "b")

    def granted(ctx: LinkerContext) -> LinkerResult:
        return LinkerResult(consumed=[(first.id, "sym:S.a")])

    def plain(ctx: LinkerContext) -> LinkerResult:
        return LinkerResult(consumed=[(second.id, "sym:S.b")])

    linkers = [
        RegisteredLinker(name="granted-one", func=granted, priority=10,
                         supersedes_consumed_stub=True),
        RegisteredLinker(name="plain-one", func=plain, priority=20),
    ]
    monkeypatch.setattr(registry, "get_all_linkers", lambda: linkers)
    ran = registry.run_all_linkers(LinkerContext(repo_root=Path("/test"), edges=[first, second]))
    assert [name for name, _ in ran][:2] == ["granted-one", "plain-one"]
    assert first.meta[KEY] == {"granted-one": [[5, *_one("sym:S.a", None)]]}
    assert first.meta["consumed_by"] == {"granted-one": "sym:S.a"}
    assert KEY not in second.meta and second.meta["consumed_by"] == {"plain-one": "sym:S.b"}


# --- the fold ----------------------------------------------------------------


def test_the_fold_keeps_every_stubs_statement_on_the_one_record() -> None:
    first, second, third = _stub(5), _stub(6), _stub(7)
    first.meta = {**first.meta, KEY: {"pass-a": [[5, *_one("sym:S.a")]]}}
    second.meta = {**second.meta, KEY: {"pass-a": [[6, *_one("sym:S.b")]],
                                        "pass-b": [[6, *_one("sym:S.b", None)]]}}
    (record,) = deduplicate_edges([first, second, third])
    assert record.meta["call_lines"] == [5, 6, 7]
    assert record.meta[KEY] == {
        "pass-a": [[5, *_one("sym:S.a")], [6, *_one("sym:S.b")]],
        "pass-b": [[6, *_one("sym:S.b", None)]],
    }


def test_the_fold_takes_a_statement_only_a_later_stub_carries_and_invents_none() -> None:
    open_first, answered_second = _stub(5), _stub(6)
    answered_second.meta = {**answered_second.meta, KEY: {"pass-a": [[6, *_one("sym:S.b")]]}}
    (record,) = deduplicate_edges([open_first, answered_second])
    assert record.id == open_first.id
    assert record.meta[KEY] == {"pass-a": [[6, *_one("sym:S.b")]]}
    (plain,) = deduplicate_edges([_stub(5), _stub(6)])
    assert KEY not in plain.meta


# --- finalize's read ---------------------------------------------------------


def _record(lines: "list[int]", stated: "dict[str, list[list[object]]] | None") -> Edge:
    """The folded record of one name's stubs at *lines*, with *stated* on it."""
    stub = _stub(lines[0])
    meta = dict(stub.meta or {})
    if len(lines) > 1:
        meta["call_lines"] = list(lines)
    if stated is not None:
        meta[KEY] = stated
    stub.meta = meta
    return stub


def test_a_record_answered_at_some_lines_is_split_and_the_open_line_stays() -> None:
    """The defect: lines 5 and 6 answered, 7 a tie left open. The open call
    must still be an unresolved edge of the caller after finalize."""
    granted = _granted()
    record = _record([5, 6, 7], {granted: [[5, *_one("sym:S.a")], [6, *_one("sym:S.b")]]})
    rank = record.rank_score
    first, second = _resolved("sym:S.a", 5), _resolved("sym:S.b", 6)
    edges = [record, first, second]
    demoted, parts = _demote_stubs_a_pass_answered(edges, BUILTIN_POLICY)
    assert demoted == 1 and len(parts) == 1
    (part,) = parts
    # The record keeps its id, its rank and the open line, and no statement
    # about lines it no longer stands for.
    assert (record.line, record.meta.get("call_lines")) == (7, None)
    assert "superseded_by" not in record.meta and KEY not in record.meta
    assert record.rank_score == rank
    # The marked part stands for the answered lines and says who answered them.
    assert part.id != record.id and part.meta["call_lines"] == [5, 6]
    assert part.meta["superseded_by"] == first.id
    assert part.meta[KEY] == {granted: [[5, *_one("sym:S.a")], [6, *_one("sym:S.b")]]}
    # Through the retirement: the open call is still in the edge list.
    edges.extend(parts)
    retired, _placeholders = retire_answered_stubs([], edges)
    assert retired == [part]
    assert [e.line for e in edges if not e.is_resolved] == [7]


def test_a_record_answered_at_every_line_is_marked_whole() -> None:
    granted = _granted()
    record = _record([5, 6], {granted: [[5, *_one("sym:S.a", None)], [6, *_one("sym:S.a", None)]]})
    held = _resolved("sym:S.a", 5)
    assert _demote_stubs_a_pass_answered([record, held], BUILTIN_POLICY) == (1, [])
    assert record.meta["superseded_by"] == held.id
    assert record.meta["superseded_by_origin"] == list(held.origin)
    assert record.meta["call_lines"] == [5, 6]


def test_with_no_statement_nothing_is_inferred_from_an_edge_that_names_the_record() -> None:
    """What the two reads this replaces did: the edge names the record's id
    and a ``consumed_by`` sits on it. Neither says which lines."""
    granted = _granted()
    record = _record([5, 7], None)
    record.meta = {**record.meta, "consumed_by": {granted: "sym:S.a"}}
    naming = _resolved("sym:S.a", 5, origin=granted, derived_from=[record.id, "sym:S"])
    edges = [record, naming]
    assert demote_superseded_stubs([], edges) == 0
    assert "superseded_by" not in record.meta and len(edges) == 2


def test_a_statement_counts_only_from_a_granted_pass_and_only_with_its_edge() -> None:
    granted = _granted()
    ungranted = _record([5], {"not-a-granted-pass": [[5, *_one("sym:S.a")]]})
    gone = _record([6], {granted: [[6, *_one("sym:Gone.m")]]})
    elsewhere = _record([7], {granted: [[9, *_one("sym:S.a")]]})  # a line the record does not hold
    held = _resolved("sym:S.a", 5)
    assert _demote_stubs_a_pass_answered(
        [ungranted, gone, elsewhere, held], BUILTIN_POLICY) == (0, [])
    assert not any("superseded_by" in e.meta for e in (ungranted, gone, elsewhere))


def test_a_record_at_the_line_cap_is_left_whole() -> None:
    granted = _granted()
    lines = list(range(1, ir._CALL_LINES_CAP + 1))
    capped = _record(lines, {granted: [[ln, *_one("sym:S.a")] for ln in lines]})
    held = _resolved("sym:S.a", 1)
    assert _demote_stubs_a_pass_answered([capped, held], BUILTIN_POLICY) == (0, [])
    assert "superseded_by" not in capped.meta
    # Control: one line fewer and the same statement marks it.
    short = _record(lines[:-1], {granted: [[ln, *_one("sym:S.a")] for ln in lines[:-1]]})
    assert _demote_stubs_a_pass_answered([short, held], BUILTIN_POLICY) == (1, [])


def test_of_two_stated_answers_to_a_line_the_first_edge_in_the_list_is_its_answer() -> None:
    granted = _granted()
    stated = {granted: [[5, *_one("sym:S.a")], [5, *_one("sym:S.b")]]}
    later, earlier = _resolved("sym:S.a", 5), _resolved("sym:S.b", 5)
    record = _record([5], stated)
    assert _demote_stubs_a_pass_answered([record, earlier, later], BUILTIN_POLICY) == (1, [])
    assert record.meta["superseded_by"] == earlier.id
    again = _record([5], stated)
    assert _demote_stubs_a_pass_answered([again, later, earlier], BUILTIN_POLICY) == (1, [])
    assert again.meta["superseded_by"] == later.id


def test_a_target_named_alone_is_met_by_a_construction_and_not_by_a_reference() -> None:
    granted = _granted()
    record = _record([3], {granted: [[3, *_one("sym:B", None)]]})
    built = _resolved("sym:B", 3, edge_type="instantiates")
    assert _demote_stubs_a_pass_answered([record, built], BUILTIN_POLICY) == (1, [])
    assert record.meta["superseded_by"] == built.id
    other = _record([3], {granted: [[3, *_one("sym:B", None)]]})
    refs = _resolved("sym:B", 3, edge_type="references")
    assert _demote_stubs_a_pass_answered([other, refs], BUILTIN_POLICY) == (0, [])


def test_a_stated_edge_is_met_only_by_that_source_target_and_type() -> None:
    granted = _granted()
    stated = {granted: [[3, "sym:other", "sym:B", "references"]]}
    record = _record([3], stated)
    answer = Edge.create(
        src="sym:other", dst="sym:B", edge_type="references", line=1, origin="a-linker",
        origin_run_id="r", evidence_type="ast_call", is_resolved=True,
    )
    assert _demote_stubs_a_pass_answered([record, answer], BUILTIN_POLICY) == (1, [])
    assert record.meta["superseded_by"] == answer.id
    # Control: the same target from the stub's own caller, as a call, is not it.
    other = _record([3], stated)
    assert _demote_stubs_a_pass_answered([other, _resolved("sym:B", 3)], BUILTIN_POLICY) == (0, [])


def test_a_marked_record_is_passed_over_and_a_resolved_edge_loses_the_statement() -> None:
    granted = _granted()
    marked = _record([5], {granted: [[5, *_one("sym:S.a")]]})
    marked.meta = {**marked.meta, "superseded_by": "edge:earlier"}
    held = _resolved("sym:S.a", 5)
    held.meta = {"kept": 1, KEY: {granted: [[5, *_one("sym:S.a")]]}}
    assert _demote_stubs_a_pass_answered([marked, held], BUILTIN_POLICY) == (0, [])
    assert marked.meta["superseded_by"] == "edge:earlier"
    # The registry cannot tell a stub from a resolved edge when it states;
    # the verdict can, and a resolved edge carries no statement.
    assert held.meta == {"kept": 1}
