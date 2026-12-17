# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the published data-flow coverage scope (INV-karud clause a3).

The clause requires that "the scope of data-flow coverage may not be left to
assumption". These tests pin two things that are easy to get silently wrong:

* the capability bits are read from PRODUCTION registries, not re-derived here
  (L53 — when a production classification exists for the thing you are
  counting, counting it yourself IS the bug); and
* the registry is populated at the moment the scope is computed. The def/use
  extractors register as an *import side effect*, so a scope computed before
  that import reports every language incapable — a clean, plausible, entirely
  wrong table. ``test_production_path_reports_the_capable_languages`` is the
  non-vacuity floor for exactly that failure (L17).
"""
import pytest

from hypergumbo_core.dataflow_scope import (
    COVERAGE_GRANULARITY,
    INCLUSION_DECIDED_BY,
    LanguageDataflowScope,
    compute_dataflow_scope,
    count_walk_verdicts,
    dataflow_scope_dict,
    render_dataflow_scope_text,
)
from hypergumbo_core.taint import (
    WALK_VERDICTS,
    TaintFlowFinding,
    load_builtin_taint_catalog,
)


def _finding(verdict: str, values: tuple = ()) -> TaintFlowFinding:
    """A real ``TaintFlowFinding``, not a stand-in.

    L53: when a production classification exists for the thing you are
    counting, counting it yourself IS the bug. ``__post_init__`` derives
    ``walk_verdict_values`` from the scalar when the tuple is empty, and that
    derivation is precisely what the mixed-row test is about -- a hand-rolled
    stub would let the test pass while production disagreed.
    """
    return TaintFlowFinding(
        taint_label="untrusted_input",
        source_symbol="s", source_primitive="p",
        sink_symbol="k", sink_primitive="q",
        sink_zone="z", sanitized=False,
        confidence="approximate", analysis_method="ddg_mixed",
        walk_verdict=verdict, walk_verdict_values=values,
    )


def _row(**kw) -> LanguageDataflowScope:
    base = {
        "language": "x",
        "catalog_sources": 1,
        "catalog_sinks": 1,
        "catalog_sanitizers": 0,
        "cfg_mapping": True,
        "atomic_statement": True,
        "def_use_extractor": True,
        "ddg_spec": True,
    }
    base.update(kw)
    return LanguageDataflowScope(**base)


class TestCapability:
    def test_all_four_bits_are_required(self) -> None:
        assert _row().dataflow_capable

    @pytest.mark.parametrize(
        "missing",
        ["cfg_mapping", "atomic_statement", "def_use_extractor", "ddg_spec"],
    )
    def test_any_missing_bit_disqualifies(self, missing: str) -> None:
        """Each bit is independently sufficient to keep the walk inert.

        This is not defensive parametrisation. A language can ship a def/use
        extractor while other bits are missing and emit zero DDG edges; a
        table that treated any one of them as optional would report such a
        language capable while its walk is inert.
        """
        row = _row(**{missing: False})
        assert not row.dataflow_capable
        assert missing in row.blockers

    def test_a_capable_language_lists_no_blockers(self) -> None:
        assert _row().blockers == ()


class TestComputeFromProduction:
    def test_production_path_reports_the_capable_languages(self) -> None:
        """NON-VACUITY FLOOR. The registered languages must read capable.

        If this fails with everything incapable, the def/use registry was
        empty when the scope was computed — the scope function is responsible
        for ensuring registration, and this is the only test that can tell.
        """
        catalog = load_builtin_taint_catalog()
        rows = compute_dataflow_scope(
            catalog, ["go", "java", "javascript", "python", "rust", "typescript"],
        )
        by_lang = {r.language: r for r in rows}
        for lang in ("go", "java", "python", "rust", "typescript"):
            assert by_lang[lang].def_use_extractor, lang
            assert by_lang[lang].ddg_spec, lang
            assert by_lang[lang].dataflow_capable, lang

    def test_java_is_covered_since_wi_gotun(self) -> None:
        """Java is fully wired: capable, no blockers, catalog sinks behind it (WI-gotun).

        A half-wired language — a CFG mapping with no ``atomic_statement`` or
        no extractor behind it — puts catalog sinks behind a language that
        looks supported. No shipped language is in that state, so the
        half-wired case is exercised by the test below.
        """
        catalog = load_builtin_taint_catalog()
        (java,) = compute_dataflow_scope(catalog, ["java"])
        assert java.dataflow_capable
        assert java.blockers == ()
        assert java.catalog_sinks > 0

    def test_a_half_wired_language_names_only_what_is_missing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A mapping, atomic statements and a spec, but no extractor: not
        capable, and ``blockers`` names the one missing piece without
        slandering the three present ones. Forced by hiding java's extractor
        from the lookup the scope reads, because the registry itself is
        re-populated by ``ensure_def_use_extractors_registered``."""
        import hypergumbo_core.dataflow_scope as scope_mod

        real = scope_mod.get_def_use_extractor
        monkeypatch.setattr(
            scope_mod, "get_def_use_extractor",
            lambda lang: None if lang == "java" else real(lang),
        )
        (java,) = compute_dataflow_scope(load_builtin_taint_catalog(), ["java"])
        assert not java.dataflow_capable
        assert java.blockers == ("def_use_extractor",)

    def test_javascript_is_covered_via_the_shared_typescript_grammar(
        self,
    ) -> None:
        """JavaScript is capable through TypeScript's CFG mapping and extractor (WI-nonad).

        JavaScript carries a large sink catalog (>50 sinks), and its CFG
        mapping and def/use extractor are shared with TypeScript under
        another key.

        ``cfg_mapping`` is asserted true THROUGH ``compute_dataflow_scope``,
        which reads ``load_cfg_mapping`` — so this also pins that the
        ``_CFG_MAPPING_ALIASES`` indirection reaches this consumer, not just
        the loader's own callers.

        Coverage here means the machinery is reachable for ``.js``. It does not
        assert any taint verdict changed; that is an A/B, not a unit test.
        """
        catalog = load_builtin_taint_catalog()
        (js,) = compute_dataflow_scope(catalog, ["javascript"])
        assert js.cfg_mapping
        assert js.atomic_statement
        assert js.def_use_extractor
        assert js.dataflow_capable
        assert js.catalog_sinks > 50

    def test_counts_come_from_the_catalog(self) -> None:
        catalog = load_builtin_taint_catalog()
        (py,) = compute_dataflow_scope(catalog, ["python"])
        assert py.catalog_sinks == len(catalog.sinks_for_language("python"))
        assert py.catalog_sources == len(catalog.sources_for_language("python"))
        assert py.catalog_sanitizers == len(
            catalog.sanitizers_for_language("python"),
        )

    def test_rows_are_sorted_and_unique(self) -> None:
        catalog = load_builtin_taint_catalog()
        rows = compute_dataflow_scope(catalog, ["python", "go", "go"])
        assert [r.language for r in rows] == ["go", "python"]

    def test_empty_language_set_yields_no_rows(self) -> None:
        assert compute_dataflow_scope(load_builtin_taint_catalog(), []) == []


class TestEmittedShape:
    def test_dict_states_what_decides_inclusion(self) -> None:
        """The a2 fact must be machine-readable, not left to prose.

        This test is the R16 trigger for the claim: a declared constant with a
        test on it, so a change to what decides inclusion (such as granting
        the §3a walk removal authority, WI-kabif) cannot reach consumers
        without coming back through here.

        The value names BOTH halves because both are true, and the asymmetry
        is asserted separately below: a flow is INCLUDED by reachability and
        the walk can only SUBTRACT. Reading ``analysis_method == "ddg"`` as
        "this flow's inclusion was decided by data flow" is therefore the
        INV-sadah misreading — a surviving ``ddg`` flow was included by
        reachability and merely corroborated.
        """
        out = dataflow_scope_dict([_row(language="python")], {"ddg": 3})
        assert out["inclusion_decided_by"] == INCLUSION_DECIDED_BY
        assert INCLUSION_DECIDED_BY == (
            "call_graph_reachability_minus_ddg_refutation"
        )
        # Reachability decides inclusion and the walk adds nothing. An edit
        # that lets the walk MINT a flow has to come back through here.
        assert INCLUSION_DECIDED_BY.startswith("call_graph_reachability")
        assert "minus" in INCLUSION_DECIDED_BY

    def test_dict_states_what_capability_does_NOT_claim(self) -> None:
        """Capability is per language; coverage is decided per function.

        Constructs the CFG does not record mean a language such as Go reads
        ``dataflow_capable`` while holding functions the walk cannot see into.
        A reader who took the bit for coverage would be making exactly the
        assumption clause (a3) forbids, so the granularity is emitted rather
        than left implicit: ``function``, because the per-function coverage
        gate decides coverage function by function (WI-joluk).

        Like ``inclusion_decided_by`` this is a declared constant with a test
        on it. Such a test guards a change to the CONSTANT, not a change in
        the code that makes it true or false: if the coverage gate changes,
        the constant and this test must be updated by hand.
        """
        out = dataflow_scope_dict([_row(language="go")], {"ddg": 1})
        assert out["coverage_granularity"] == COVERAGE_GRANULARITY
        assert COVERAGE_GRANULARITY == "function"

    def test_forfeit_disclosure_is_a_pair_and_always_present(self) -> None:
        """Per-function granularity is only honest if the cost is published:
        a function that forfeits may not refute (WI-mugop). A bare count
        cannot be read — 400 of 800 and 400 of 40,000 are different facts —
        so both halves are emitted, zero-filled like every other key, so
        their absence never has to be interpreted."""
        out = dataflow_scope_dict(
            [_row(language="go")], {"ddg": 1},
            functions_walkable=1329, functions_forfeited=611,
        )
        assert out["functions_walkable"] == 1329
        assert out["functions_forfeited"] == 611
        bare = dataflow_scope_dict([_row(language="go")], {"ddg": 1})
        assert bare["functions_walkable"] == 0
        assert bare["functions_forfeited"] == 0

    def test_dict_carries_rows_and_findings(self) -> None:
        out = dataflow_scope_dict(
            [_row(language="python"), _row(language="javascript",
                                           cfg_mapping=False)],
            {"structural": 2, "ddg": 1},
        )
        assert [r["language"] for r in out["languages"]] == [
            "python", "javascript",
        ]
        assert out["languages"][0]["dataflow_capable"] is True
        assert out["languages"][1]["dataflow_capable"] is False
        assert out["languages"][1]["blockers"] == ["cfg_mapping"]
        assert out["findings_by_analysis_method"] == {"structural": 2, "ddg": 1}
        assert out["findings_total"] == 3

    def test_dict_is_json_serialisable(self) -> None:
        import json
        json.dumps(dataflow_scope_dict([_row()], {"ddg": 1}))

    def test_text_names_each_language_and_its_verdict(self) -> None:
        lines = render_dataflow_scope_text(
            [_row(language="python"),
             _row(language="javascript", cfg_mapping=False,
                  atomic_statement=False, def_use_extractor=False,
                  ddg_spec=False, catalog_sinks=83)],
            {"structural": 1},
        )
        body = "\n".join(lines)
        assert "python" in body
        assert "javascript" in body
        assert "83" in body
        assert "cfg_mapping" in body
        assert "call-graph reachability" in body
        # The text says "wired", never "adjudicable" — the latter reads as a
        # completeness claim the block is not making, and the caveat that not
        # every function is modelled must travel with it.
        assert "wired" in body
        assert "adjudicable" not in body
        assert "NOT that every function" in body

    def test_text_reports_zero_findings_without_dividing_by_zero(self) -> None:
        lines = render_dataflow_scope_text([_row()], {})
        assert any("0" in line for line in lines)

    def test_text_is_empty_when_nothing_was_analyzed(self) -> None:
        """No taint-capable language means no scope to publish, not a blank header."""
        assert render_dataflow_scope_text([], {}) == []


_RUN = {"label": "ipc_message", "uses_found": 2}
_CPP = {"language": "cpp", "cfg_mapping": False, "ddg_spec": False}


class TestBesideTheCxxValueWalk:
    """A run in which C++ values were followed (``--taint-overlay``).

    Its findings were ADDED by a walk, so every sentence that says reachability
    decides and no walk adds must say which arm it is about.
    """

    def test_the_dict_says_so(self) -> None:
        out = dataflow_scope_dict(
            [_row(**_CPP)], {"cxx_value_flow": 2}, cxx_value_flow=[_RUN])
        assert out["inclusion_decided_by"].startswith(INCLUSION_DECIDED_BY + ", except cxx_value_flow")
        assert out["cxx_value_flow"] == [_RUN]
        # Control: no such walk, no such key.
        assert "cxx_value_flow" not in dataflow_scope_dict([_row(**_CPP)], {})

    def test_the_text_says_which_arm_it_is_about(self) -> None:
        rows = [_row(**_CPP), _row(language="objc", ddg_spec=False)]
        body = "\n".join(render_dataflow_scope_text(
            rows, {"cxx_value_flow": 2, "structural": 1}, cxx_value_flow=[_RUN]))
        cpp, objc = (next(ln for ln in body.splitlines() if ln.startswith(f"  {lang}"))
                     for lang in ("cpp", "objc"))
        assert "ipc_message values are followed by the C++ value walk" in cpp
        assert objc.endswith("(missing: ddg_spec)")
        assert "for every finding above but the 2 cxx_value_flow one(s)" in body
        assert "no flow is ever added by the §3a walk of the call-graph arm." in body
        plain = "\n".join(render_dataflow_scope_text(rows, {"structural": 1}))
        assert "no flow is ever added by the walk." in plain
        assert "for every finding above, so" in plain
        assert "C++ value walk" not in plain


class TestWalkVerdictDisclosure:
    """Make ``flows_removed_by_walk: 0`` readable (INV-busis, option (c)).

    This module's founding argument is that "0 precise findings" is unreadable
    without scope, because "looked everywhere and found nothing" and "was
    structurally incapable of looking" have opposite consequences for a
    security reader on identical evidence. The same holds for the module's
    OWN removal count. ``flows_removed_by_walk: 0`` sits beside a
    ``findings_by_analysis_method`` rollup in which ``ddg_mixed`` collapses
    THREE walk verdicts, so without a per-verdict breakdown a reader cannot
    tell a walk that adjudicated and refuted nothing from a walk that never
    got to look. Only ``refuted`` can remove a flow.

    Closing the walk's escapes is not pursued (a declared limitation).
    Accepting that limit without disclosing its consequence would make it a
    silent one, so the breakdown is the user-visible half of that decision.
    """

    def test_a_unanimous_row_is_counted_under_its_verdict(self) -> None:
        counts = count_walk_verdicts([
            _finding("escaped"), _finding("escaped"), _finding("reached"),
        ])
        assert counts["escaped"] == 2
        assert counts["reached"] == 1

    def test_every_verdict_key_is_always_present(self) -> None:
        """Zeros are emitted, so an absent key never reads as 'not applicable'.

        The module's own convention, stated for ``sanitizer_scope``: "a
        disclosure that appears only when it has something to say teaches a
        consumer to treat its absence as 'not applicable' rather than 'zero'".
        """
        counts = count_walk_verdicts([])
        # EXACT, not a subset: adding a verdict to taint's vocabulary without
        # teaching this breakdown about it would silently dump the new cell
        # into ``unrecorded``, and the disclosure would read as complete while
        # hiding it. That is the R16 pattern this module already uses for
        # ``INCLUSION_DECIDED_BY`` -- a declared claim with a test on it, so it
        # cannot quietly outlive its truth.
        assert set(counts) == set(WALK_VERDICTS) | {"mixed", "unrecorded"}
        assert set(counts.values()) == {0}

    def test_a_MIXED_row_is_not_attributed_to_its_first_member(self) -> None:
        """The whole reason ``walk_verdict_values`` exists (INV-muhij A).

        On a collapsed row the scalar is ``grp[0]``'s, and a group's members
        need not agree. Counting the scalar would publish a clean, plausible,
        entirely wrong breakdown -- and would do it in the direction that
        flatters the tool, since a row standing for one confirmed and three
        escaped members would read as fully adjudicated.
        """
        row = _finding("reached", values=("reached", "escaped"))
        counts = count_walk_verdicts([row])
        assert counts["mixed"] == 1
        assert counts["reached"] == 0, (
            "a mixed row was attributed to grp[0]'s scalar"
        )

    def test_a_row_with_no_recorded_verdict_is_counted_not_dropped(self) -> None:
        """``""`` is a real cell (a finding deserialized from an older map).

        Dropping it would make the breakdown fail to sum to the finding total,
        which is the one arithmetic a reader can check.
        """
        counts = count_walk_verdicts([_finding("")])
        assert counts["unrecorded"] == 1

    def test_the_breakdown_sums_to_the_number_of_findings(self) -> None:
        findings = [
            _finding("reached"), _finding("escaped"), _finding(""),
            _finding("refuted", values=("refuted", "reached")),
        ]
        assert sum(count_walk_verdicts(findings).values()) == len(findings)

    def test_dict_publishes_the_breakdown(self) -> None:
        out = dataflow_scope_dict(
            [_row(language="python")], {"ddg_mixed": 2},
            walk_verdicts=count_walk_verdicts([
                _finding("escaped"), _finding("not_attempted"),
            ]),
        )
        assert out["walk_verdicts"]["escaped"] == 1
        assert out["walk_verdicts"]["not_attempted"] == 1
        assert out["walk_verdicts"]["refuted"] == 0

    def test_dict_publishes_the_breakdown_even_when_not_supplied(self) -> None:
        """Shape stability: the key is present on every run, like its siblings."""
        out = dataflow_scope_dict([_row()], {"ddg": 1})
        assert "walk_verdicts" in out
        assert out["walk_verdicts"]["reached"] == 0

    def test_text_says_only_unconfirmed_can_remove(self) -> None:
        """The text reader gets it too -- a json-only disclosure is half shipped."""
        lines = render_dataflow_scope_text(
            [_row(language="python")], {"ddg_mixed": 140},
            flows_removed_by_walk=0,
            walk_verdicts=count_walk_verdicts(
                [_finding("escaped")] * 14 + [_finding("not_attempted")] * 139
            ),
        )
        blob = "\n".join(lines)
        assert "refuted" in blob
        assert "escaped 14" in blob
        assert "not_attempted 139" in blob
        # The point of the line: 0 removals beside 139 not_attempted is NOT
        # evidence the walk looked and found nothing.
        assert "did not get to look" in blob

    def test_text_still_renders_with_no_breakdown_supplied(self) -> None:
        lines = render_dataflow_scope_text([_row()], {"ddg": 1})
        assert any("Flows REMOVED" in line for line in lines)
