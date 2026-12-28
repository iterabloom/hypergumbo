# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/same_site.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/merge_producers.py
"""Two producers' edges for one call are compared where the callee's name is.

``Edge.line`` is where a call EXPRESSION starts. In a chain written over
several lines every call's expression starts on the chain's first line, and
a type backend places its edge for a call where the callee's name is::

    22:  t.Views().Commits().
    23:      Press(key)

A syntax producer that states the name's position (``meta["callee_token"]``)
is met there: its stub for ``Press`` (line 22, token on 23) is answered by a
backend's edge at 23, and is folded with a backend's library edge at 23. A
producer that states no token is met on its own line, as before. The line of
the edge itself never moves: other stages join a call to the statement that
starts on it.
"""
from __future__ import annotations

from typing import Any

import pytest

from hypergumbo_core.analyze import registry as _registry_mod
from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.analyze.merge_producers import merge_producer_records
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_ITEM,
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    as_emitted,
    last_segment,
    register_analyzer,
)
from hypergumbo_core.identity_schemes import SCIP_STABLE_ID_PREFIX, STABLE_ID_PREFIX
from hypergumbo_core.ir import Edge, ExternalRef, Span, Symbol, call_meeting_lines
from hypergumbo_core.same_site import SameSiteAnswers

RUN_GO, RUN_SCIP = "run-go", "run-goscip"
RUNS: list[dict[str, Any]] = [
    {"execution_id": RUN_GO, "pass": "go"},
    {"execution_id": RUN_SCIP, "pass": "goscip"},
]
CALLER = "go:pkg/a.go:20-40:run:function"
PRESS = "go:pkg/v.go:8-8:V.Press:method"
STUB = "go:external:0-0:Press:unresolved"
LIBRARY_REF = ExternalRef(lang="go", module_path="example.com/ui.View", name="Press")
LIBRARY = "go:example.com/ui.View:0-0:Press:unresolved"


def _noop(repo_root: Any) -> AnalysisResult:  # pragma: no cover - never called
    return AnalysisResult(symbols=[], edges=[], run=None)


@pytest.fixture(autouse=True)
def two_producers():
    saved, saved_flag = dict(_registry_mod._ANALYZER_REGISTRY), _registry_mod._discovered
    _registry_mod._ANALYZER_REGISTRY.clear()
    _registry_mod._discovered = True
    register_analyzer("go", backend="tree-sitter", priority=50,
                      merge=MergeAnchor(name_key=last_segment("."), span_role=SPAN_ROLE_ITEM,
                                        observes=()))(_noop)
    register_analyzer("goscip", backend="scip", emits_origin="scip", priority=45,
                      languages=["go"],
                      merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN,
                                        observes=()))(_noop)
    yield
    _registry_mod._ANALYZER_REGISTRY.clear()
    _registry_mod._ANALYZER_REGISTRY.update(saved)
    _registry_mod._discovered = saved_flag


def _symbols() -> list[Symbol]:
    return [
        Symbol(id=CALLER, name="run", kind="function", language="go", path="pkg/a.go",
               span=Span(20, 40, 0, 0), origin="go", origin_run_id=RUN_GO,
               stable_id=f"{STABLE_ID_PREFIX}run"),
        Symbol(id="go:pkg/a.go:20-20:run:function", name="run", kind="function", language="go",
               path="pkg/a.go", span=Span(20, 20, 5, 8), origin="scip", origin_run_id=RUN_SCIP,
               stable_id=f"{SCIP_STABLE_ID_PREFIX}run"),
        Symbol(id=PRESS, name="V.Press", kind="method", language="go", path="pkg/v.go",
               span=Span(8, 8, 0, 0), origin="go", origin_run_id=RUN_GO),
    ]


def _edge(dst: str, *, line: int, origin: str, run: str, resolved: bool = False,
          ref: ExternalRef | None = None, **meta: Any) -> Edge:
    edge = Edge.create(src=CALLER, dst=dst, edge_type="calls", line=line, origin=[origin],
                       evidence_type="ast_call", confidence=0.75, origin_run_id=run)
    edge.is_resolved = resolved
    edge.dst_ref = ref
    edge.meta = {**(edge.meta or {}), "callee_name": "Press", **meta}
    return edge


def _stub(line: int = 22, **meta: Any) -> Edge:
    return _edge(STUB, line=line, origin="go", run=RUN_GO, **meta)


def _backend(line: int, *, library: bool = False) -> Edge:
    if library:
        return _edge(LIBRARY, line=line, origin="scip", run=RUN_SCIP, ref=LIBRARY_REF)
    return _edge(PRESS, line=line, origin="scip", run=RUN_SCIP, resolved=True)


# ---- where a call can be met -------------------------------------------------

@pytest.mark.parametrize(("meta", "expected"), [
    ({}, {22: (22,)}),
    ({"callee_token": [23, 6]}, {22: (22, 23)}),
    ({"callee_token": [22, 12]}, {22: (22,)}),                      # a call on one line
    ({"callee_token": (23, 6)}, {22: (22, 23)}),                    # a tuple, as built in memory
    ({"callee_token": [21, 0]}, {22: (22,)}),                       # above the call: not its token
    ({"callee_token": "23:6"}, {22: (22,)}),
    ({"callee_token": [23]}, {22: (22,)}),
    ({"callee_token": ["23", 6]}, {22: (22,)}),
    ({"call_lines": [22, 29], "callee_token_values": [[23, 6], [30, 6]]},
     {22: (22, 23), 29: (29, 30)}),
    ({"call_lines": [22, 29], "callee_token_values": [None, [30, 6]]},
     {22: (22,), 29: (29, 30)}),                                    # one site states none
    ({"call_lines": [22], "callee_token_values": [[22, 4], [22, 19]]}, {22: (22,)}),
    ({"call_lines": [22], "callee_token_values": [[23, 4], [24, 4]]}, {22: (22, 23, 24)}),
    # the nested case the docstring names: the outer call's token goes to the inner line
    ({"call_lines": [10, 15], "callee_token_values": [[15, 9], [20, 4]]},
     {10: (10,), 15: (15, 20)}),
])
def test_the_lines_a_call_can_be_met_on(meta: dict, expected: dict) -> None:
    assert call_meeting_lines(_stub(**meta)) == expected


# ---- an answered stub --------------------------------------------------------

def _answers(*edges: Edge) -> SameSiteAnswers:
    return SameSiteAnswers(_symbols(), list(edges), in_repo=lambda edge: edge.is_resolved)


def test_a_backend_s_edge_on_the_token_s_line_answers_the_stub() -> None:
    stub, answer = _stub(callee_token=[23, 6]), _backend(23)
    assert _answers(stub, answer).of(stub) == ([22], {22: answer})
    assert _answers(stub, answer).wholly(stub)
    assert stub.line == 22, "the stub's own line is where the expression starts"


def test_a_stub_that_states_no_token_is_met_on_its_own_line_only() -> None:
    stub, answer = _stub(), _backend(23)
    assert _answers(stub, answer).of(stub) == ([22], {})
    same_line = _backend(22)
    assert _answers(stub, same_line).of(stub) == ([22], {22: same_line})


def test_an_edge_on_neither_line_answers_nothing() -> None:
    stub = _stub(callee_token=[23, 6])
    assert _answers(stub, _backend(24)).of(stub) == ([22], {})


def test_each_site_of_a_collapsed_stub_is_met_at_its_own_token() -> None:
    stub = _stub(call_lines=[22, 29], callee_token_values=[[23, 6], [30, 6]])
    low = _backend(30)
    lines, answered = _answers(stub, low).of(stub)
    assert (lines, answered) == ([22, 29], {29: low}), "the first call is still open"
    both = [_backend(23), _backend(30)]
    assert _answers(stub, *both).wholly(stub)


def test_another_callee_on_the_token_s_line_is_another_call() -> None:
    stub = _stub(callee_token=[23, 6])
    other = _backend(23)
    other.dst = CALLER  # an edge to a record of another name
    assert _answers(stub, other).of(stub) == ([22], {})


# ---- the fold with a backend's library edge -----------------------------------

def _merge(edges: list[Edge]):
    return merge_producer_records(_symbols(), edges, [dict(r) for r in RUNS]), edges


def test_a_module_less_stub_is_folded_with_the_library_edge_at_its_token() -> None:
    stub, library = _stub(callee_token=[23, 6]), _backend(23, library=True)
    report, edges = _merge([stub, library])
    assert report.external_folds == 1
    (survivor,) = edges
    assert survivor.dst == LIBRARY and survivor.dst_ref == LIBRARY_REF
    assert survivor.line == 22 and "call_lines" not in survivor.meta, "one call, one site"
    assert survivor.origin == ["go", "scip"]


def test_without_a_token_the_two_lines_are_two_calls() -> None:
    report, edges = _merge([_stub(), _backend(23, library=True)])
    assert report.external_folds == 0 and len(edges) == 2


def test_two_accounts_of_one_resolved_call_are_one_site() -> None:
    """Both producers name the same target: the edges fold (section 11), and
    the fold is one call site, not the union of two lines."""
    syntax = _edge(PRESS, line=22, origin="go", run=RUN_GO, resolved=True, callee_token=[23, 6])
    report, edges = _merge([syntax, _backend(23)])
    (survivor,) = edges
    assert report.edges_folded == 1
    assert survivor.line == 22 and "call_lines" not in survivor.meta
    assert survivor.origin == ["go", "scip"]


def test_two_accounts_on_two_lines_with_no_token_stay_two_sites() -> None:
    syntax = _edge(PRESS, line=22, origin="go", run=RUN_GO, resolved=True)
    _report, edges = _merge([syntax, _backend(23)])
    (survivor,) = edges
    assert survivor.meta["call_lines"] == [22, 23]
