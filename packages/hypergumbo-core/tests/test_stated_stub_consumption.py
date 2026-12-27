# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/finalize.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/registry.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
"""A linker states the stubs it found answered by an edge already held.

ADR-0057 §14.1 marks a stub superseded when the resolved edge that consumed
it names it in ``derived_from``. When another producer (a second backend, or
the analyzer) already holds the resolved ``(src, T)`` edge, the linker mints
no duplicate, so no edge names the stub: before this, the stub stayed at full
rank in a two-backend run where a one-backend run marked it. The linker now
returns the pair in ``LinkerResult.consumed``; the registry stamps the stub's
``meta["consumed_by"]`` (pass id -> target id) and, for a pass that may
supersede, which call lines it answered (``meta["answered_lines"]``);
finalize marks the stub on that statement, against the resolved edge that
reaches the target (``test_answered_lines_statement.py`` holds the statement
and its read line by line).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.arbitration import BUILTIN_POLICY
from hypergumbo_core.finalize import (
    _demote_stubs_a_pass_answered,
    _passes_that_may_supersede,
    demote_superseded_stubs,
)
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import (
    LinkerContext,
    LinkerResult,
    stamp_answered,
    stamp_consumed,
)


def _inherited_calls_pass_id() -> str:
    from hypergumbo_core.linkers.registry import get_all_linkers
    from hypergumbo_core.pass_metadata import _resolve_linker_pass_id

    (linker,) = [lk for lk in get_all_linkers() if lk.name == "inherited-calls-linker"]
    return _resolve_linker_pass_id(linker)


def _py(sid: str, name: str, kind: str, path: str = "/m.py") -> Symbol:
    return Symbol(
        id=sid, name=name, kind=kind, language="python", path=path,
        span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", meta=None,
    )


def _stub(src: str, callee: str, receiver_type_hint: str, line: int = 3) -> Edge:
    return make_unresolved_edge(
        lang="python", src_id=src, callee_name=callee, line=line,
        pass_id="test-pass", run_id="test-run", module_hint="external",
        receiver_type_hint=receiver_type_hint,
    )


def _held(src: str, dst: str, line: int = 3, origin: str = "second-backend") -> Edge:
    """A resolved call edge another producer already holds."""
    return Edge.create(
        src=src, dst=dst, edge_type="calls", line=line, origin=origin,
        origin_run_id="r", evidence_type="ast_call", is_resolved=True,
    )


def test_a_typed_receivers_own_method_already_held_is_stated() -> None:
    cls = _py("sym:S", "S", "class")
    method = _py("sym:S.m", "S.m", "method")
    caller = _py("sym:run", "run", "function", path="/c.py")
    stub = _stub(caller.id, "m", "S")
    ctx = LinkerContext(repo_root=Path("/"), symbols=[cls, method, caller],
                        edges=[_held(caller.id, method.id), stub])
    result = link_inherited_calls(ctx)
    assert result.edges == []
    assert result.consumed == [(stub.id, method.id)]


def test_an_inherited_method_already_held_is_stated() -> None:
    base = _py("sym:Base", "Base", "class")
    method = _py("sym:Base.m", "Base.m", "method")
    sub = _py("sym:Sub", "Sub", "class")
    caller = _py("sym:run", "run", "function", path="/c.py")
    stub = _stub(caller.id, "m", "Sub")
    extends = Edge.create(src=sub.id, dst=base.id, edge_type="extends", line=1,
                          origin="test", origin_run_id="test")
    ctx = LinkerContext(repo_root=Path("/"), symbols=[base, method, sub, caller],
                        edges=[extends, _held(caller.id, method.id), stub])
    result = link_inherited_calls(ctx)
    assert result.edges == []
    assert result.consumed == [(stub.id, method.id)]


def test_a_second_stub_of_one_caller_is_stated_against_the_linkers_own_edge() -> None:
    """The linker's own first resolution hides the second stub too."""
    cls = _py("sym:S", "S", "class")
    method = _py("sym:S.m", "S.m", "method")
    caller = _py("sym:run", "run", "function", path="/c.py")
    first, second = _stub(caller.id, "m", "S", line=3), _stub(caller.id, "m", "S", line=4)
    result = link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=[cls, method, caller], edges=[first, second]))
    assert [e.derived_from[0] for e in result.edges] == [first.id]
    assert result.consumed == [(second.id, method.id)]


# --- the registry's stamp ---------------------------------------------------


def test_the_stamp_names_the_target_per_pass_and_keeps_the_first() -> None:
    stub = _stub("sym:run", "m", "S")
    shared_meta = stub.meta
    resolved = _held("sym:run", "sym:S.m")
    stamp_consumed(
        LinkerResult(consumed=[(stub.id, "sym:S.m"), (stub.id, "sym:Other.m"),
                               (resolved.id, "sym:S.m"), ("absent", "sym:S.m")]),
        "pass-a", [stub, resolved],
    )
    stamp_consumed(LinkerResult(consumed=[(stub.id, "sym:T.m")]), "pass-b", [stub, resolved])
    assert stub.meta["consumed_by"] == {"pass-a": "sym:S.m", "pass-b": "sym:T.m"}
    # Copy-on-write: a meta dict shared with another record is not changed.
    assert shared_meta is not None and "consumed_by" not in shared_meta
    # A resolved edge consumes nothing; it is never stamped.
    assert "consumed_by" not in (resolved.meta or {})


def test_no_consumption_no_stamp() -> None:
    stub = _stub("sym:run", "m", "S")
    before = stub.meta
    stamp_consumed(LinkerResult(), "pass-a", [stub])
    assert stub.meta is before


# --- finalize's read --------------------------------------------------------


def _stamped(pass_id: str, target: str) -> Edge:
    """A stub as the registry leaves it when *pass_id* states it consumed."""
    stub = _stub("sym:run", "m", "S")
    result = LinkerResult(consumed=[(stub.id, target)])
    stamp_consumed(result, pass_id, [stub])
    stamp_answered(result, pass_id, [stub])
    return stub


def test_a_stub_stamped_by_a_granted_pass_is_marked_against_the_held_edge() -> None:
    granted = _inherited_calls_pass_id()
    assert granted in _passes_that_may_supersede()
    stub, held = _stamped(granted, "sym:S.m"), _held("sym:run", "sym:S.m")
    base = stub.rank_score if stub.rank_score is not None else stub.confidence
    assert _demote_stubs_a_pass_answered([stub, held], BUILTIN_POLICY) == (1, [])
    assert stub.meta["superseded_by"] == held.id
    assert stub.meta["superseded_by_origin"] == list(held.origin)
    assert stub.rank_score == base * BUILTIN_POLICY.superseded_stub_rank_factor


def test_no_mark_without_a_grant_or_without_the_held_edge() -> None:
    granted = _inherited_calls_pass_id()
    ungranted = _stamped("not-a-granted-pass", "sym:S.m")
    absent = _stamped(granted, "sym:Gone.m")
    held = _held("sym:run", "sym:S.m")
    assert _demote_stubs_a_pass_answered([ungranted, absent, held], BUILTIN_POLICY) == (0, [])
    assert "superseded_by" not in ungranted.meta
    assert "superseded_by" not in absent.meta


def test_a_stub_both_named_and_stated_is_halved_once() -> None:
    """Named by an edge and listed as consumed, by one pass: one statement,
    one mark, against the first resolved edge that reaches the target."""
    granted = _inherited_calls_pass_id()
    stub, held = _stub("sym:run", "m", "S"), _held("sym:run", "sym:S.m")
    naming = Edge.create(
        src="sym:run", dst="sym:S.m", edge_type="calls", line=4, origin=granted,
        origin_run_id="r", evidence_type="ast_call", is_resolved=True,
        derived_from=[stub.id, "sym:S"],
    )
    result = LinkerResult(edges=[naming], consumed=[(stub.id, "sym:S.m")])
    stamp_answered(result, granted, [stub])
    assert stub.meta["answered_lines"] == {granted: [
        [3, "sym:run", "sym:S.m", None], [3, "sym:run", "sym:S.m", "calls"],
    ]}
    base = stub.rank_score if stub.rank_score is not None else stub.confidence
    demote_superseded_stubs([], [stub, held, naming])
    assert stub.meta["superseded_by"] == held.id
    assert stub.rank_score == base * BUILTIN_POLICY.superseded_stub_rank_factor


def test_the_two_backend_chain_marks_what_the_one_backend_run_marks() -> None:
    """Linker -> registry stamp -> finalize: the stub a one-backend run marks
    through the linker's own edge is marked through the held edge when a
    second backend already holds it."""
    cls = _py("sym:S", "S", "class")
    method = _py("sym:S.m", "S.m", "method")
    caller = _py("sym:run", "run", "function", path="/c.py")
    stub = _stub(caller.id, "m", "S")
    held = _held(caller.id, method.id)
    edges = [held, stub]
    result = link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=[cls, method, caller], edges=edges))
    stamp_consumed(result, _inherited_calls_pass_id(), edges)
    stamp_answered(result, _inherited_calls_pass_id(), edges)
    demote_superseded_stubs([cls, method, caller], edges + result.edges)
    assert stub.meta["superseded_by"] == held.id
