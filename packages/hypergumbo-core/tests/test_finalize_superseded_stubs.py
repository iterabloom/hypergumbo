# SPDX-License-Identifier: AGPL-3.0-or-later
"""ADR-0057 §14 / WI-lihis: a resolved edge demotes a same-site external stub.

The rule, on synthetic edges from two declared Python producers: an
unresolved edge (``is_resolved=False``, dst an external stub) is demoted —
``rank_score`` scaled by ``SUPERSEDED_STUB_RANK_FACTOR``, never deleted,
``confidence`` untouched — when a RESOLVED edge shares its ``src``, one of
its call lines, its ``edge_type`` and its declared callee name key, and that
resolved edge carries an anchored producer (a registered analyzer, not a
linker) the stub's own ``origin`` lacks. The stamp
``meta.superseded_by`` / ``meta.superseded_by_origin`` records which edge
did it, so a low ``rank_score`` is never an unexplained number. Every
condition has a test that removes it and sees no demotion: a different
callee on the same line is a different call, the same producer's two calls
on one line are not a contradiction, and two stubs never demote each other.
"""
from __future__ import annotations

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
from hypergumbo_core.finalize import SUPERSEDED_STUB_RANK_FACTOR, demote_superseded_stubs
from hypergumbo_core.ir import Edge, ExternalRef, Span, Symbol
from hypergumbo_core.linkers.registry import LinkerResult, stamp_answered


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


CALLER = "python:pkg/a.py:1-9:main:function"
WRAP = "python:pkg/b.py:20-30:Result.wrap:method"
OTHER = "python:pkg/b.py:40-50:Result.other:method"
STUB = "python:<external>:0-0:wrap:external_symbol"


def _symbols() -> list[Symbol]:
    def sym(id_: str, name: str, kind: str, path: str, start: int, end: int) -> Symbol:
        return Symbol(id=id_, name=name, kind=kind, language="python", path=path,
                      span=Span(start, end, 0, 0), origin="python", origin_run_id="r")
    return [
        sym(CALLER, "main", "function", "pkg/a.py", 1, 9),
        sym(WRAP, "Result.wrap", "method", "pkg/b.py", 20, 30),
        sym(OTHER, "Result.other", "method", "pkg/b.py", 40, 50),
    ]


def _edge(dst: str, *, origin: list[str], line: int = 5, resolved: bool, edge_type: str = "calls",
          confidence: float = 0.5, lines: list[int] | None = None) -> Edge:
    edge = Edge.create(src=CALLER, dst=dst, edge_type=edge_type, line=line, origin=origin,
                       evidence_type="ast_call_direct", confidence=confidence, origin_run_id="r")
    edge.is_resolved = resolved
    if not resolved:
        edge.dst_ref = ExternalRef(lang="python", module_path="", name="wrap")
    if lines is not None:
        edge.meta = {**(edge.meta or {}), "call_lines": lines}
    edge.rank_score = confidence
    return edge


class TestTheRule:
    def test_a_resolved_call_from_another_producer_demotes_the_same_site_stub(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=["scip"], resolved=True, confidence=0.85)
        edges = [stub, resolved]
        assert demote_superseded_stubs(_symbols(), edges) == 1
        assert len(edges) == 2  # never deleted
        assert stub.rank_score == pytest.approx(0.5 * SUPERSEDED_STUB_RANK_FACTOR)
        assert stub.confidence == 0.5  # ADR-0039 ruling 3: never on confidence
        assert stub.meta["superseded_by"] == resolved.id
        assert stub.meta["superseded_by_origin"] == ["scip"]
        assert resolved.rank_score == 0.85 and "superseded_by" not in (resolved.meta or {})

    def test_a_merged_two_producer_edge_also_supersedes(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=["python", "scip"], resolved=True, confidence=0.95)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 1
        assert stub.meta["superseded_by_origin"] == ["python", "scip"]

    def test_a_shared_call_line_counts_not_only_the_first(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False, line=5, lines=[5, 8])
        resolved = _edge(WRAP, origin=["scip"], resolved=True, line=8)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 1


class TestTheCalleeNameIsReadFromItsLosslessHome:
    """INV-difud. The id's name slot is deliberately lossy (ADR-0036 R1) and
    ``meta['callee_name']`` is the lossless home the producer stamps. Reading
    the slot instead makes an escaped name fail the key comparison, so the
    demotion is silently MISSED — a false negative in the direction that leaves
    a wrong answer at equal standing with the right one."""

    #: ``Result::wrap`` after the id's ``:`` -> ``.`` fold. ``last_segment(".")``
    #: reads the escaped form as ``wrap`` and the real name as ``Result::wrap``.
    ESCAPED_TARGET = "python:pkg/b.py:60-70:Result..wrap:method"
    ESCAPED_STUB = "python:<external>:0-0:Result..wrap:external_symbol"

    def _escaped_symbols(self) -> list[Symbol]:
        return _symbols() + [Symbol(
            id=self.ESCAPED_TARGET, name="Result::wrap", kind="method", language="python",
            path="pkg/b.py", span=Span(60, 70, 0, 0), origin="python", origin_run_id="r")]

    def test_an_escaped_name_still_reaches_its_demotion(self) -> None:
        stub = _edge(self.ESCAPED_STUB, origin=["python"], resolved=False)
        stub.dst_ref = None  # WI-huzuv: no ref when the module is the sentinel
        stub.meta = {**(stub.meta or {}), "callee_name": "Result::wrap"}
        resolved = _edge(self.ESCAPED_TARGET, origin=["scip"], resolved=True)
        assert demote_superseded_stubs(self._escaped_symbols(), [stub, resolved]) == 1
        assert stub.meta["superseded_by"] == resolved.id

    def test_without_the_lossless_home_the_lossy_slot_is_still_read(self) -> None:
        """No meta, no ref — the id remains the fallback rather than a raise."""
        stub = _edge(STUB, origin=["python"], resolved=False)
        stub.dst_ref = None
        stub.meta = {k: v for k, v in (stub.meta or {}).items() if k != "callee_name"}
        resolved = _edge(WRAP, origin=["scip"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 1


class TestWhatDoesNotDemote:
    def test_the_factor_is_the_policys(self) -> None:
        from hypergumbo_core.arbitration import ArbitrationPolicy

        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=["scip"], resolved=True, confidence=0.85)
        policy = ArbitrationPolicy(superseded_stub_rank_factor=0.25)
        assert demote_superseded_stubs(_symbols(), [stub, resolved], policy=policy) == 1
        assert stub.rank_score == pytest.approx(0.5 * 0.25)

    def test_a_different_callee_on_the_same_line_is_a_different_call(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(OTHER, origin=["scip"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 0
        assert stub.rank_score == 0.5 and "superseded_by" not in (stub.meta or {})

    def test_the_same_producers_two_calls_on_one_line_are_not_a_contradiction(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=["python"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 0

    def test_a_different_line_does_not_supersede(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False, line=5)
        resolved = _edge(WRAP, origin=["scip"], resolved=True, line=6)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 0

    def test_a_different_edge_type_does_not_supersede(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=["scip"], resolved=True, edge_type="references")
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 0

    def test_two_stubs_never_demote_each_other(self) -> None:
        a = _edge(STUB, origin=["python"], resolved=False)
        b = _edge(STUB, origin=["scip"], resolved=False)
        assert demote_superseded_stubs(_symbols(), [a, b]) == 0

    def test_a_language_with_one_registered_producer_is_untouched(self) -> None:
        _registry_mod._ANALYZER_REGISTRY.pop("pyscip")
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=["scip"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 0

    def test_a_stub_without_a_dst_ref_reads_the_callee_from_its_id(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False)
        stub.dst_ref = None
        resolved = _edge(WRAP, origin=["scip"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 1

    def test_an_unset_rank_score_is_taken_from_confidence(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False)
        stub.rank_score = None
        resolved = _edge(WRAP, origin=["scip"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 1
        assert stub.rank_score == pytest.approx(0.5 * SUPERSEDED_STUB_RANK_FACTOR)


class TestOnlyAnAnchoredProducerSupersedes:
    """ADR-0057 §14 (Open question 4): only an anchored producer supersedes.

    The origin condition tests INDEPENDENT OBSERVATION, not pass-id
    inequality. A linker's resolution of a stub is built from that stub's own
    ``src``, ``line`` and parsed callee, so under a pass-id-inequality test
    nearly every linker resolution would demote the very stub it refined. A
    refinement of one observation is not a second observation (§13 case 2).
    """

    def test_two_producers_registered_but_only_one_ran_demotes_nothing(self) -> None:
        """THE CONTROL: it reaches the origin gate, so it can fail.

        ``test_a_language_with_one_registered_producer_is_untouched`` pops
        ``pyscip`` from the REGISTRY, which makes ``merge_participants`` return
        ``[]`` and the pass early-return before the origin gate is ever
        consulted — so it cannot observe the production state: both
        producers REGISTERED (the monorepo installs both) and only one RUN. This leaves the registry exactly as production has it and varies
        what is in the graph instead.
        """
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=["inherited-calls-linker"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 0

    def test_a_linker_resolution_never_supersedes(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=["method-call-recovery-linker"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 0

    def test_a_stub_a_linker_emitted_is_not_superseded_by_an_analyzer(self) -> None:
        """The symmetric half. Both sides must be an anchored producer's edge:
        a linker's stub has no second observer either, whichever direction the
        origin difference runs."""
        stub = _edge(STUB, origin=["inherited-calls-linker"], resolved=False)
        resolved = _edge(WRAP, origin=["python"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 0

    def test_the_declared_origin_spelling_is_accepted(self) -> None:
        """``pyscip`` registers under that NAME and declares
        ``emits_origin="scip"``, because the shared SCIP translation stamps
        that synthetic pass id on every record (ADR-0044). Both spellings name
        the same anchored producer and both are accepted; recognising only the
        registration name would silently disarm the rule for the only backends
        it exists to serve. The declaration is what is read — reading
        ``backend`` instead would get the right answer off the wrong field.
        (history: INV-gabak)"""
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=["scip"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 1

    def test_the_analyzer_name_spelling_is_accepted(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=["pyscip"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 1

    def test_the_survey_case_that_ranked_a_field_over_a_correct_stub(self) -> None:
        """A linker's wrong binding must not demote a correct stub.

        The shape, from a survey of this repository:
        ``tree_sitter.Language(tree_sitter_rust.language())``. The producer
        says ``tree_sitter_rust.language`` and is RIGHT;
        ``method-call-recovery-linker`` can bind the call to
        ``Symbol.language`` — a dataclass FIELD in ``ir.py`` — and letting
        that edge supersede would halve the correct answer's rank in favour
        of the fabrication.
        """
        stub = _edge(STUB, origin=["python"], resolved=False)
        stub.dst_ref = ExternalRef(lang="python", module_path="tree_sitter_rust", name="wrap")
        resolved = _edge(WRAP, origin=["method-call-recovery-linker"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 0
        assert "superseded_by" not in (stub.meta or {})
        assert stub.rank_score == 0.5  # untouched


class TestOnlyAnAbstainingStubIsSuperseded:
    """§15.1 applied to §14: a PARTIAL external key abstains on its module, so
    an in-repo answer FILLS it (§1's abstention rule, §4's fill-when-empty). A
    COMPLETE key STATES one, an in-repo answer CONTRADICTS it, and §11 rules
    that a disagreement on ``dst`` is two edges — a contest, not a
    supersession, and §10 settles a contest only by a cited ``docs/audits/``
    table, of which none exists for external-vs-in-repo.
    """

    def test_a_stub_that_states_a_module_is_contested_not_superseded(self) -> None:
        stub = _edge(STUB, origin=["python"], resolved=False)
        stub.dst_ref = ExternalRef(lang="python", module_path="builtins", name="wrap")
        resolved = _edge(WRAP, origin=["scip"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 0

    def test_an_empty_module_path_states_nothing_and_is_still_superseded(self) -> None:
        """``_edge``'s default. An ``ExternalRef`` with an empty module path
        states nothing either — ``ir.stated_module_of`` is the one reader of
        that fact, shared with §15's fold, so the two rules cannot drift."""
        stub = _edge(STUB, origin=["python"], resolved=False)
        assert stub.dst_ref is not None and stub.dst_ref.module_path == ""
        resolved = _edge(WRAP, origin=["scip"], resolved=True)
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 1


class TestADerivationStampSupersedesWhatItConsumed:
    """ADR-0057 §14.1 (WI-togad): the consuming pass NAMES the stub it used.

    §14's same-site rule reconstructs the supersession relation downstream, by
    matching ``src``, a call line, ``edge_type`` and a callee name key over the
    post-dedup graph. That reconstruction produces false demotions (Open
    question 4): the key cannot tell "this pass refined this stub" from "this
    pass bound a different call that happens to share the line and short
    name". A pass that CONSUMED a stub already knows
    which one, and ``Edge.derived_from`` is where it says so — the relation
    becomes a stated fact rather than a re-derivation, with no name or line
    matching involved.

    Not every pass may stamp its way to a demotion. The permission is declared
    on the linker registration and granted on measured precision: see
    ``docs/audits/0020-recovery-linker-supersession-precision.md``.
    """

    @staticmethod
    def _stated(*edges: Edge) -> list[Edge]:
        """*edges* as the linker registry leaves them: an edge that names
        another in ``derived_from`` is its pass's answer to it, written on
        the named edge (``stamp_answered``). Finalize reads that statement,
        never ``derived_from`` itself."""
        graph = list(edges)
        for edge in graph:
            if edge.derived_from:
                stamp_answered(LinkerResult(edges=[edge]), edge.origin[0], graph)
        return graph

    @staticmethod
    def _pair(origin: str) -> tuple[Edge, Edge]:
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=[origin], resolved=True, line=99)
        resolved.derived_from = [stub.id, CALLER]
        return stub, resolved

    def test_a_declared_pass_demotes_the_stub_it_names(self) -> None:
        stub, resolved = self._pair("inherited-calls-linker")
        assert demote_superseded_stubs(_symbols(), self._stated(stub, resolved)) == 1
        assert stub.meta["superseded_by"] == resolved.id
        assert stub.meta["superseded_by_origin"] == ["inherited-calls-linker"]
        assert stub.rank_score == pytest.approx(0.5 * SUPERSEDED_STUB_RANK_FACTOR)

    def test_it_needs_no_shared_line_or_name(self) -> None:
        """The whole point: the relation is stated, so none of the same-site
        key's four components is consulted. The resolved edge here sits on a
        different line and its target's name never matches the stub's callee
        under any key."""
        stub = _edge(STUB, origin=["python"], resolved=False, line=5)
        resolved = _edge(OTHER, origin=["inherited-calls-linker"], resolved=True, line=4242)
        resolved.derived_from = [stub.id]
        assert demote_superseded_stubs(_symbols(), self._stated(stub, resolved)) == 1

    def test_an_undeclared_pass_stamps_without_effect(self) -> None:
        """``method-call-recovery-linker`` resolves a material share of its
        edges wrongly and no shipped signal separates the wrong ones —
        ``disambiguation_fallback`` appears on wrong and right edges alike
        (docs/audits/0020). It stamps its consumed edge, because the
        provenance is true and useful; it does not get to demote on it."""
        stub, resolved = self._pair("method-call-recovery-linker")
        assert demote_superseded_stubs(_symbols(), self._stated(stub, resolved)) == 0
        assert "superseded_by" not in (stub.meta or {})

    def test_a_symbol_reference_in_derived_from_demotes_nothing(self) -> None:
        """``derived_from`` mixes Symbol and Edge ids. Only an edge reference
        naming an UNRESOLVED edge is a supersession; a symbol id that happens
        to be listed is upstream evidence of a different kind."""
        stub = _edge(STUB, origin=["python"], resolved=False)
        resolved = _edge(WRAP, origin=["inherited-calls-linker"], resolved=True)
        resolved.derived_from = [CALLER, WRAP, OTHER]
        assert demote_superseded_stubs(_symbols(), self._stated(stub, resolved)) == 0

    def test_a_named_edge_that_is_resolved_is_not_demoted(self) -> None:
        """The registry states on it all the same (it cannot tell yet);
        finalize takes the statement off an edge its verdict resolved."""
        stub, resolved = self._pair("inherited-calls-linker")
        stub.is_resolved = True
        assert demote_superseded_stubs(_symbols(), self._stated(stub, resolved)) == 0
        assert "answered_lines" not in stub.meta and "superseded_by" not in stub.meta

    def test_an_edge_that_names_a_stub_demotes_nothing_without_the_statement(self) -> None:
        """``derived_from`` alone is not read: a folded record keeps one
        stub's id, and the edge that names it says nothing of the record's
        other lines."""
        stub, resolved = self._pair("inherited-calls-linker")
        assert demote_superseded_stubs(_symbols(), [stub, resolved]) == 0
        assert "superseded_by" not in (stub.meta or {})

    def test_a_stub_is_demoted_once_not_twice(self) -> None:
        """The stated relation and the same-site key can both hold. The stated
        one wins and the rank is halved once — two passes over one stub would
        quarter it and make the factor a lie."""
        stub = _edge(STUB, origin=["python"], resolved=False)
        stated = _edge(WRAP, origin=["inherited-calls-linker"], resolved=True)
        stated.derived_from = [stub.id]
        same_site = _edge(WRAP, origin=["scip"], resolved=True)
        assert demote_superseded_stubs(_symbols(), self._stated(stub, stated, same_site)) == 1
        assert stub.rank_score == pytest.approx(0.5 * SUPERSEDED_STUB_RANK_FACTOR)
        assert stub.meta["superseded_by_origin"] == ["inherited-calls-linker"]

    def test_it_runs_for_a_language_with_one_anchored_producer(self) -> None:
        """The same-site rule needs two anchored producers and returns 0
        without them. A stated derivation needs no second observer at all —
        the pass that consumed the stub is the only witness required."""
        _registry_mod._ANALYZER_REGISTRY.pop("pyscip")
        stub, resolved = self._pair("inherited-calls-linker")
        assert demote_superseded_stubs(_symbols(), self._stated(stub, resolved)) == 1

    def test_two_resolutions_naming_one_stub_demote_it_once(self) -> None:
        """A stub can be consumed by more than one resolution — the walk
        reaches the same unresolved call from two class hints. The second
        stamp is skipped, so the rank is halved once and
        ``superseded_by`` names the first resolution rather than flickering
        between them."""
        stub = _edge(STUB, origin=["python"], resolved=False)
        first = _edge(WRAP, origin=["inherited-calls-linker"], resolved=True)
        second = _edge(OTHER, origin=["inherited-calls-linker"], resolved=True)
        first.derived_from = [stub.id]
        second.derived_from = [stub.id]
        assert demote_superseded_stubs(_symbols(), self._stated(stub, first, second)) == 1
        assert stub.rank_score == pytest.approx(0.5 * SUPERSEDED_STUB_RANK_FACTOR)
        assert stub.meta["superseded_by"] == first.id

    def test_the_grant_names_the_pass_it_was_measured_on(self) -> None:
        """A named entry, not a count. The linker registry is populated by an
        import side-effect, so an empty one would make every test above pass
        for the wrong reason — a §14.1 path that silently demotes nothing
        looks identical to one that correctly declines."""
        from hypergumbo_core.finalize import _passes_that_may_supersede

        granted = _passes_that_may_supersede()
        # 0020 (inherited-calls), 0024 (build-target), 0025 (js-module),
        # 0032 (site-resolution); ipdl-actor: the generated ``Send`` method a
        # stub names has no definition but the IPDL message.
        assert granted == {"inherited-calls-linker", "build-target-linker",
                           "js-module-linker", "site-resolution-linker",
                           "ipdl-actor-linker"}
