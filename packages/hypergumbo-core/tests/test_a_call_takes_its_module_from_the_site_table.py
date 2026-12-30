# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/merge_producers.py
"""ADR-0057 section 15.8: a call left without a module takes the one a
backend's index names at the call's callee token.

Section 15.2 folds two EDGES at one ``src`` and line. A backend's index
gives no declaration to an anonymous callback, an object-literal method or
top-level code, so for a call written there it has no edge at the syntax
arm's ``src``, and the stub stays partial beside nothing. The site table
(``scip.sites``) says what the index references at a token, whoever the
caller is; where every occurrence at the stub's callee token is one and the
same library member, the stub's key is completed from it.

Not asserted: that the named module is correct (the backend stated one, the
syntax arm abstained); anything about a stub that names a module in its
``dst``; anything about a token the table does not name as one member.
"""
from __future__ import annotations

from typing import Any, Optional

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
from hypergumbo_core.ir import Edge, ExternalRef, Span, Symbol, callee_tokens
from hypergumbo_core.scip.sites import LibraryTarget, SiteTarget

RUN_JS, RUN_SCIP = "run-js", "run-tsscip"
RUNS: list[dict[str, Any]] = [
    {"execution_id": RUN_JS, "pass": "js"},
    {"execution_id": RUN_SCIP, "pass": "tsscip"},
]
CALLER = "typescript:src/app.ts:3-9:run:function"
CALLBACK = "typescript:src/app.ts:5-7:<anonymous>:function"
STUB = "typescript:external:0-0:push:unresolved"
PUSH = LibraryTarget(module="Array", name="push", run_id=RUN_SCIP)


def _noop(repo_root: Any) -> AnalysisResult:  # pragma: no cover - never called
    return AnalysisResult(symbols=[], edges=[], run=None)


@pytest.fixture(autouse=True)
def two_producers():
    saved, saved_flag = dict(_registry_mod._ANALYZER_REGISTRY), _registry_mod._discovered
    _registry_mod._ANALYZER_REGISTRY.clear()
    _registry_mod._discovered = True
    register_analyzer("js", backend="tree-sitter", priority=50, languages=["typescript"],
                      merge=MergeAnchor(name_key=last_segment("."), span_role=SPAN_ROLE_ITEM,
                                        observes=()))(_noop)
    register_analyzer("tsscip", backend="scip", priority=45, languages=["typescript"],
                      merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN,
                                        observes=()))(_noop)
    yield
    _registry_mod._ANALYZER_REGISTRY.clear()
    _registry_mod._ANALYZER_REGISTRY.update(saved)
    _registry_mod._discovered = saved_flag


def _symbols() -> list[Symbol]:
    """``run``, which both producers emit (what makes the language a merge
    participant), and a callback inside it that only the syntax arm has."""
    return [
        Symbol(id=CALLER, name="run", kind="function", language="typescript",
               path="src/app.ts", span=Span(3, 9, 0, 0), origin="js",
               origin_run_id=RUN_JS, stable_id=f"{STABLE_ID_PREFIX}incumbent"),
        Symbol(id="typescript:src/app.ts:3-3:run:function", name="run", kind="function",
               language="typescript", path="src/app.ts", span=Span(3, 3, 9, 12), origin="scip",
               origin_run_id=RUN_SCIP, stable_id=f"{SCIP_STABLE_ID_PREFIX}moniker"),
        Symbol(id=CALLBACK, name="<anonymous>", kind="function", language="typescript",
               path="src/app.ts", span=Span(5, 7, 0, 0), origin="js",
               origin_run_id=RUN_JS, stable_id=f"{STABLE_ID_PREFIX}callback"),
    ]


def _stub(dst: str = STUB, *, src: str = CALLBACK, run: str = RUN_JS, edge_type: str = "calls",
          token: Optional[list[int]] = None, tokens: Optional[list[list[int]]] = None,
          callee: Optional[str] = "push", ref: Optional[ExternalRef] = None,
          resolved: bool = False) -> Edge:
    edge = Edge.create(src=src, dst=dst, edge_type=edge_type, line=6, origin=["js"],
                       evidence_type="ast_call", confidence=0.75, origin_run_id=run)
    edge.is_resolved = resolved
    edge.dst_ref = ref
    meta = dict(edge.meta or {})
    if callee is not None:
        meta["callee_name"] = callee
    if tokens is not None:
        meta["callee_token_values"] = tokens
    elif token is not None:
        meta["callee_token"] = token
    edge.meta = meta or None
    return edge


def _merge(edges: list[Edge], sites: Any, runs: Optional[list[dict[str, Any]]] = None):
    return merge_producer_records(
        _symbols(), edges, [dict(r) for r in (runs or RUNS)], site_references=sites)


def _at(token: tuple[int, int], *entries: Any) -> dict[str, dict[tuple[int, int], tuple[Any, ...]]]:
    return {"src/app.ts": {token: tuple(entries)}}


class TestTheKeyIsCompleted:
    def test_a_stub_in_a_callback_takes_the_module_named_at_its_token(self) -> None:
        stub = _stub(token=[6, 11])
        before = stub.id
        report = _merge([stub], _at((6, 11), PUSH))
        assert stub.dst_ref == ExternalRef(lang="typescript", module_path="Array", name="push")
        assert stub.dst == "typescript:Array:0-0:push:unresolved"
        assert stub.id != before and stub.edge_key is None
        assert stub.attribution == {"dst_ref": ["tsscip"]}
        assert report.modules_filled == 1

    def test_the_edge_stays_the_syntax_arm_s(self) -> None:
        stub = _stub(token=[6, 11])
        _merge([stub], _at((6, 11), PUSH))
        assert (stub.src, stub.origin, stub.origin_run_id, stub.is_resolved, stub.line) == (
            CALLBACK, ["js"], RUN_JS, False, 6)
        assert stub.meta is not None and stub.meta["callee_name"] == "push"

    def test_several_declarations_of_one_token_that_are_one_member(self) -> None:
        """An overload declared in two library files is two occurrences, and
        the backend's one answer for the token is the entry of each."""
        stub = _stub(token=[6, 11])
        _merge([stub], _at((6, 11), PUSH, PUSH))
        assert stub.dst_ref is not None and stub.dst_ref.module_path == "Array"

    def test_a_construction_is_completed_too(self) -> None:
        stub = _stub("typescript:external:0-0:Map:unresolved", edge_type="instantiates",
                     callee="Map", token=[6, 8])
        _merge([stub], _at((6, 8), LibraryTarget(module="Map", name="Map", run_id=RUN_SCIP)))
        assert stub.dst == "typescript:Map:0-0:Map:unresolved"

    def test_a_record_that_stands_for_several_sites_needs_every_one(self) -> None:
        both = _stub(tokens=[[6, 11], [7, 4]])
        sites = {"src/app.ts": {(6, 11): (PUSH,), (7, 4): (PUSH,)}}
        _merge([both], sites)
        assert both.dst_ref is not None and both.dst_ref.module_path == "Array"

    def test_the_name_is_compared_under_the_incumbent_s_name_key(self) -> None:
        """The incumbent's key is the last segment: ``items.push`` is ``push``.
        The completed key carries the member's name: what the producer wrote
        in front of it, for want of a module, is the module's part now."""
        stub = _stub("typescript:external:0-0:items.push:unresolved", callee=None, token=[6, 11])
        _merge([stub], _at((6, 11), PUSH))
        assert stub.dst_ref == ExternalRef(lang="typescript", module_path="Array", name="push")
        assert stub.dst == "typescript:Array:0-0:push:unresolved"
        assert stub.meta is None or "callee_name" not in stub.meta

    def test_a_callee_name_that_held_the_owner_follows_the_key(self) -> None:
        """``String::with_capacity`` written as the name by a producer that
        knew no module: the completed edge reads as that producer's own
        module-named calls do."""
        stub = _stub("typescript:external:0-0:Box.make:unresolved", callee="Box.make", token=[6, 11])
        _merge([stub], _at((6, 11), LibraryTarget(module="lib.Box", name="make", run_id=RUN_SCIP)))
        assert stub.dst == "typescript:lib.Box:0-0:make:unresolved"
        assert stub.meta is not None and stub.meta["callee_name"] == "make"

    def test_a_callee_name_that_is_another_fact_is_left(self) -> None:
        """A ``callee_name`` that is not the name the key was read from is
        not this rule's to rewrite."""
        stub = _stub("typescript:external:0-0:Box.make:unresolved", callee="Box.make", token=[6, 11])
        assert stub.meta is not None
        stub.meta = {**stub.meta, "callee_name": "make"}
        _merge([stub], _at((6, 11), LibraryTarget(module="lib.Box", name="make", run_id=RUN_SCIP)))
        assert stub.meta["callee_name"] == "make"


class TestWhatIsLeftAsItIs:
    def _unchanged(self, stub: Edge, sites: Any, **kwargs: Any) -> None:
        dst, ref, edge_id = stub.dst, stub.dst_ref, stub.id
        report = _merge([stub], sites, **kwargs)
        assert (stub.dst, stub.dst_ref, stub.id, stub.attribution) == (dst, ref, edge_id, None)
        assert report.modules_filled == 0

    def test_a_stub_whose_dst_names_a_module(self) -> None:
        """``console.log`` as the syntax arm writes it: no ``dst_ref``, and a
        module in the ``dst``. What code wrote stays."""
        self._unchanged(
            _stub("typescript:console:0-0:log:unresolved", callee="log", token=[6, 11]),
            _at((6, 11), LibraryTarget(module="Console", name="log", run_id=RUN_SCIP)))

    def test_an_edge_that_states_its_module(self) -> None:
        ref = ExternalRef(lang="typescript", module_path="net", name="push")
        self._unchanged(_stub(ref=ref, token=[6, 11]), _at((6, 11), PUSH))

    def test_a_resolved_edge(self) -> None:
        self._unchanged(_stub(resolved=True, token=[6, 11]), _at((6, 11), PUSH))

    def test_an_edge_that_is_no_call(self) -> None:
        self._unchanged(_stub(edge_type="references", token=[6, 11]), _at((6, 11), PUSH))

    def test_an_edge_of_no_anchored_producer(self) -> None:
        self._unchanged(_stub(run="a-linker-run", token=[6, 11]), _at((6, 11), PUSH))

    def test_an_edge_to_a_record(self) -> None:
        self._unchanged(_stub(CALLER, token=[6, 11]), _at((6, 11), PUSH))

    def test_a_stub_of_a_language_with_one_producer(self) -> None:
        self._unchanged(
            _stub("python:external:0-0:push:unresolved", token=[6, 11]), _at((6, 11), PUSH))

    def test_a_stub_that_states_no_token(self) -> None:
        self._unchanged(_stub(), _at((6, 11), PUSH))

    def test_a_stub_one_of_whose_sites_states_no_token(self) -> None:
        self._unchanged(_stub(tokens=[[6, 11], "nowhere"]), _at((6, 11), PUSH))  # type: ignore[list-item]

    def test_a_caller_whose_file_has_no_table(self) -> None:
        self._unchanged(_stub(token=[6, 11]), {"src/other.ts": {(6, 11): (PUSH,)}})

    def test_a_caller_that_is_no_record(self) -> None:
        self._unchanged(_stub(src="typescript:src/gone.ts:1-2:f:function", token=[6, 11]),
                        _at((6, 11), PUSH))

    def test_a_token_the_table_has_no_occurrence_at(self) -> None:
        self._unchanged(_stub(token=[6, 11]), _at((6, 12), PUSH))

    def test_a_token_that_references_a_record(self) -> None:
        record = SiteTarget(path="src/lib.ts", moniker="scip-typescript npm p 1.0.0 `lib.ts`/push().")
        self._unchanged(_stub(token=[6, 11]), _at((6, 11), record))

    def test_a_token_with_an_occurrence_the_backend_gave_no_name(self) -> None:
        self._unchanged(_stub(token=[6, 11]), _at((6, 11), PUSH, None))
        self._unchanged(_stub(token=[6, 11]), _at((6, 11), None, PUSH))

    def test_a_token_that_names_two_members(self) -> None:
        other = LibraryTarget(module="Stack", name="push", run_id=RUN_SCIP)
        self._unchanged(_stub(token=[6, 11]), _at((6, 11), PUSH, other))

    def test_two_sites_that_name_different_members(self) -> None:
        other = LibraryTarget(module="Stack", name="push", run_id=RUN_SCIP)
        self._unchanged(_stub(tokens=[[6, 11], [7, 4]]),
                        {"src/app.ts": {(6, 11): (PUSH,), (7, 4): (other,)}})

    def test_a_member_of_another_name(self) -> None:
        self._unchanged(_stub(token=[6, 11]),
                        _at((6, 11), LibraryTarget(module="Array", name="pop", run_id=RUN_SCIP)))

    def test_a_stub_with_no_name(self) -> None:
        self._unchanged(_stub("typescript:external:0-0::unresolved", callee=None, token=[6, 11]),
                        _at((6, 11), PUSH))

    def test_a_name_stated_by_the_stub_s_own_producer(self) -> None:
        own = LibraryTarget(module="Array", name="push", run_id=RUN_JS)
        self._unchanged(_stub(token=[6, 11]), _at((6, 11), own))

    def test_a_name_stated_by_a_run_that_is_no_anchored_producer(self) -> None:
        stray = LibraryTarget(module="Array", name="push", run_id="some-other-run")
        self._unchanged(_stub(token=[6, 11]), _at((6, 11), stray))

    def test_no_table_at_all(self) -> None:
        for nothing in (None, {}):
            self._unchanged(_stub(token=[6, 11]), nothing)


class TestTheTokensOfAnEdge:
    def test_one_site(self) -> None:
        assert callee_tokens(_stub(token=[6, 11])) == [(6, 11)]

    def test_several_sites(self) -> None:
        assert callee_tokens(_stub(tokens=[[6, 11], [7, 4]])) == [(6, 11), (7, 4)]

    @pytest.mark.parametrize("stated", [None, [6], [6, "11"], "6:11", [6, 11, 0]])
    def test_a_site_without_a_token_is_none(self, stated: Any) -> None:
        edge = _stub()
        edge.meta = {"callee_token": stated} if stated is not None else None
        assert callee_tokens(edge) is None


class TestAStubThatWaitsForABackend:
    """A syntax analyzer writes a call it can say nothing about as a stub
    that carries ``awaits_backend``, so that the site table can name it. The
    merge takes the fact off a stub it names; every stub that still carries
    it afterwards is removed, so a map never holds the fact and a run with no
    backend holds no such stub."""

    @staticmethod
    def _waiting(**more: Any) -> Edge:
        stub = _stub(**more)
        stub.meta = {**(stub.meta or {}), "awaits_backend": True}
        return stub

    def test_the_stub_builder_writes_the_fact_only_when_asked(self) -> None:
        from hypergumbo_core.analyze.base import make_unresolved_edge
        asked = make_unresolved_edge("rust", CALLER, "flush", 6, "rust", RUN_JS,
                                     call_construct="method", awaits_backend=True)
        plain = make_unresolved_edge("rust", CALLER, "flush", 6, "rust", RUN_JS,
                                     call_construct="method")
        assert asked.meta is not None and asked.meta["awaits_backend"] is True
        assert plain.meta is not None and "awaits_backend" not in plain.meta

    def test_a_named_stub_loses_the_fact_and_is_kept(self) -> None:
        from hypergumbo_core.analyze.merge_producers import drop_stubs_no_backend_named
        stub = self._waiting(token=[6, 11])
        edges = [stub]
        _merge(edges, _at((6, 11), PUSH))
        assert stub.dst == "typescript:Array:0-0:push:unresolved"
        assert stub.meta is not None and "awaits_backend" not in stub.meta
        assert stub.meta["callee_name"] == "push", "its other facts are kept"
        assert drop_stubs_no_backend_named(edges) == 0
        assert edges == [stub]

    def test_a_stub_nobody_named_is_removed(self) -> None:
        """The table names nothing at its token, or two different members."""
        from hypergumbo_core.analyze.merge_producers import drop_stubs_no_backend_named
        unnamed = self._waiting(token=[6, 11])
        other = LibraryTarget(module="Set", name="push", run_id=RUN_SCIP)
        torn = self._waiting(token=[6, 30], src=CALLER)
        plain = _stub(token=[6, 50], callee="frob", dst="typescript:external:0-0:frob:unresolved")
        edges = [unnamed, torn, plain]
        _merge(edges, {"src/app.ts": {(6, 30): (PUSH, other)}})
        assert drop_stubs_no_backend_named(edges) == 2
        assert edges == [plain], "a stub that does not wait is not this function's to remove"

    def test_with_no_backend_every_such_stub_is_removed(self) -> None:
        """One producer, no site table: the merge is a no-op and names none."""
        from hypergumbo_core.analyze.merge_producers import drop_stubs_no_backend_named
        waiting = [self._waiting(token=[6, 11]), self._waiting(token=[7, 2], src=CALLER)]
        plain = _stub(token=[6, 50], callee="frob", dst="typescript:external:0-0:frob:unresolved")
        edges = [*waiting, plain]
        merge_producer_records(_symbols()[:1], edges, [dict(RUNS[0])])
        assert drop_stubs_no_backend_named(edges) == 2
        assert edges == [plain]

    def test_the_removal_is_in_place_and_of_nothing_else(self) -> None:
        from hypergumbo_core.analyze.merge_producers import drop_stubs_no_backend_named
        resolved = _stub(dst=CALLBACK, src=CALLER, resolved=True, callee=None)
        edges = [resolved]
        held = edges
        assert drop_stubs_no_backend_named(edges) == 0
        assert edges is held and edges == [resolved]
