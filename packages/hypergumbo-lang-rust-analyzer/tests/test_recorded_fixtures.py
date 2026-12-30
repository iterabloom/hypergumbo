# SPDX-License-Identifier: AGPL-3.0-or-later
"""The committed aardvark-dns recording is what it says (ADR-0057 §12, WI-romuh).

A recorded fixture is a claim about a producer; these tests keep the claim
checkable. The index parses with the shipped ``scip_pb2``; its counts are
the ones the recorded module states; every document it names is a file in
the committed crate (so the recording and the source it was taken from
cannot drift apart silently); and — the number every later row builds on —
under the anchors both Rust arms declare, the live tree-sitter arm run on
the committed crate pairs exactly the SCIP definitions the module says it
does. The pairing here is computed inline by the declared rule, not by the
merge pass (WI-kokiz), so it is an independent reference for the merge pass
to reproduce. Later classes run both arms through the merge pass, the
backend-agreement instrument and same-site supersession, and pin their
numbers to the recorded module's tallies.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze.registry import (
    MergeAnchor,
    ensure_discovered,
    get_analyzer,
)
from hypergumbo_core.analyze.base import populate_kind_stable_ids
from hypergumbo_core.analyze.merge_producers import (
    drop_stubs_no_backend_named,
    merge_producer_records,
)
from hypergumbo_core.arbitration import ArbitrationPolicy
from hypergumbo_core.finalize import (
    SUPERSEDED_STUB_RANK_FACTOR,
    demote_superseded_stubs,
    retire_answered_stubs,
)
from hypergumbo_core.ir import Symbol, deduplicate_edges
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.descriptor import is_local_symbol
from hypergumbo_lang_mainstream.rust import analyze_rust
from hypergumbo_lang_rust_analyzer.translate import translate_scip_to_hg

from recorded_rust_analyzer_1_94_0 import (
    AARDVARK_DNS_ATTRIBUTE_AGREEMENT,
    AARDVARK_DNS_EDGE_OVERLAP,
    AARDVARK_DNS_PAIRED_PER_CATEGORY,
    AARDVARK_DNS_SCIP_ONLY_PER_CATEGORY,
    AARDVARK_DNS_COUNTS,
    AARDVARK_DNS_AGREEMENT_TALLY,
    AARDVARK_DNS_CALL_SITE_TALLY,
    AARDVARK_DNS_PAIRING,
    AARDVARK_DNS_UPSTREAM_COMMIT,
    PRODUCER_VERSION,
    aardvark_dns_crate_root,
    aardvark_dns_index_bytes,
)


@pytest.fixture(scope="module")
def index() -> scip_pb2.Index:
    parsed = scip_pb2.Index()
    parsed.ParseFromString(aardvark_dns_index_bytes())
    return parsed


class TestTheRecordingIsWhatItSays:
    def test_the_producer_is_pinned(self, index: scip_pb2.Index) -> None:
        tool = index.metadata.tool_info
        assert f"{tool.name} {tool.version}" == PRODUCER_VERSION
        assert AARDVARK_DNS_UPSTREAM_COMMIT == "4444d90fee"

    def test_the_project_root_is_the_committed_crate_not_a_machine_path(
        self, index: scip_pb2.Index,
    ) -> None:
        assert index.metadata.project_root == "file:///recorded/aardvark_dns/crate"

    def test_the_counts_match(self, index: scip_pb2.Index) -> None:
        docs = list(index.documents)
        counts = {
            "documents": len(docs),
            "global_definitions": sum(
                1 for d in docs for o in d.occurrences
                if o.symbol_roles & scip_pb2.SymbolRole.Definition
                and not is_local_symbol(o.symbol)
            ),
            "local_definitions": sum(
                1 for d in docs for o in d.occurrences
                if o.symbol_roles & scip_pb2.SymbolRole.Definition
                and is_local_symbol(o.symbol)
            ),
            "reference_occurrences": sum(
                1 for d in docs for o in d.occurrences
                if not o.symbol_roles & scip_pb2.SymbolRole.Definition
            ),
        }
        assert counts == AARDVARK_DNS_COUNTS

    def test_every_indexed_document_is_a_committed_source_file(
        self, index: scip_pb2.Index,
    ) -> None:
        root = aardvark_dns_crate_root()
        assert (root / "LICENSE").is_file() and (root / "build.rs").is_file()
        missing = [d.relative_path for d in index.documents if not (root / d.relative_path).is_file()]
        assert missing == []
        # And the other way: every .rs file in the crate was indexed.
        on_disk = {p.relative_to(root).as_posix() for p in root.rglob("*.rs")}
        assert on_disk == {d.relative_path for d in index.documents}


def _anchors() -> tuple[MergeAnchor, MergeAnchor]:
    ensure_discovered()
    incumbent, scip = get_analyzer("rust"), get_analyzer("rust_analyzer")
    assert incumbent is not None and scip is not None
    assert isinstance(incumbent.merge, MergeAnchor)
    assert isinstance(scip.merge, MergeAnchor)
    return incumbent.merge, scip.merge


def _read_crate_file(path: str) -> bytes | None:
    candidate = aardvark_dns_crate_root() / path
    return candidate.read_bytes() if candidate.is_file() else None


class TestTheDeclaredAnchorsPairTheRecordedDefinitions:
    def test_pairing_under_the_declared_rule(self) -> None:
        """150 of 169, none ambiguous. The rule, spelled out once so the
        merge pass has a reference to reproduce: same path, equal declared
        name keys, SCIP token line inside the tree-sitter item span."""
        incumbent, scip_anchor = _anchors()
        scip_symbols, _edges = translate_scip_to_hg(aardvark_dns_index_bytes(), _read_crate_file)
        tree_sitter: list[Symbol] = list(analyze_rust(aardvark_dns_crate_root()).symbols)
        assert len(scip_symbols) == AARDVARK_DNS_PAIRING["scip_definitions"]

        by_key: dict[tuple[str, str], list[Symbol]] = {}
        for symbol in tree_sitter:
            by_key.setdefault((symbol.path, incumbent.name_key(symbol.name)), []).append(symbol)

        paired = ambiguous = 0
        unpaired: Counter[str] = Counter()
        unpaired_names: list[str] = []
        kinds_agree: Counter[bool] = Counter()
        const_on_both = 0
        disagreements: Counter[tuple[str, str]] = Counter()
        for symbol in scip_symbols:
            twins = [
                t for t in by_key.get((symbol.path, scip_anchor.name_key(symbol.name)), [])
                if t.span.start_line <= symbol.span.start_line <= t.span.end_line
            ]
            if len(twins) == 1:
                paired += 1
                same = symbol.kind == twins[0].kind
                kinds_agree[same] += 1
                const_on_both += same and symbol.kind == "const"
                if not same:
                    disagreements[(symbol.kind, twins[0].kind)] += 1
            elif twins:
                ambiguous += 1
            else:
                unpaired[symbol.kind] += 1
                if symbol.kind != "namespace":
                    unpaired_names.append(symbol.name)

        assert {
            "scip_definitions": len(scip_symbols),
            "paired": paired,
            "ambiguous": ambiguous,
            "unpaired_namespace": unpaired["namespace"],
            "unpaired_type_alias": unpaired["type_alias"],
            "unpaired_variable": unpaired["variable"],
        } == AARDVARK_DNS_PAIRING
        # The one non-namespace leftover is a `static` inside a function body,
        # which the tree-sitter arm emits no Symbol for by its module-level
        # rule; the two `type` aliases pair through their `type_alias` Symbols
        # (WI-bamar).
        assert sorted(unpaired_names) == ["DNSBACKEND"]
        # The SCIP arm reads the producer's declared kind (WI-gapup), and a
        # Rust `const` item is `const` on both arms (stable-id v15), so the
        # paired records agree on kind throughout.
        measured_kind = {
            "paired": paired,
            "agree": kinds_agree[True],
            "disagree": kinds_agree[False],
            "const_on_both": const_on_both,
        }
        assert measured_kind == {k: AARDVARK_DNS_AGREEMENT_TALLY[k] for k in measured_kind}
        assert set(disagreements) == set()

    def test_the_fixture_is_not_the_incumbents_output_in_disguise(self) -> None:
        """The recorded arm must carry something the incumbent does not, or a
        pairing count proves nothing: every SCIP record has a raw moniker and
        a token span, which no tree-sitter record has."""
        scip_symbols, _edges = translate_scip_to_hg(aardvark_dns_index_bytes(), _read_crate_file)
        callables = [s for s in scip_symbols if s.kind == "method"]
        assert callables and all("scip_symbol" in s.meta for s in callables)
        assert all(s.span.start_line == s.span.end_line for s in callables)
        tree_sitter = analyze_rust(aardvark_dns_crate_root()).symbols
        assert not any("scip_symbol" in (s.meta or {}) for s in tree_sitter)


class TestTheCallEdgesAgreeWithTheIncumbentWhereBothSeeTheCall:
    def test_call_site_tally(self) -> None:
        """A SCIP reference whose target is a declared callable is ``calls``
        (WI-zapuk); on paired endpoints those are the same edges the
        tree-sitter arm emits, and carry the same type. The 113 field-target edges
        keep ``references`` (the row's "field references keep a non-calls
        type"). Twins are found by pairing symbols through the declared
        anchors and then matching (src, dst)."""
        incumbent, scip_anchor = _anchors()
        scip_symbols, scip_edges = translate_scip_to_hg(aardvark_dns_index_bytes(), _read_crate_file)
        result = analyze_rust(aardvark_dns_crate_root())
        tree_sitter_symbols, tree_sitter_edges = list(result.symbols), list(result.edges)

        by_key: dict[tuple[str, str], list[Symbol]] = {}
        for symbol in tree_sitter_symbols:
            by_key.setdefault((symbol.path, incumbent.name_key(symbol.name)), []).append(symbol)
        twin_of: dict[str, str] = {}
        for symbol in scip_symbols:
            twins = [
                t for t in by_key.get((symbol.path, scip_anchor.name_key(symbol.name)), [])
                if t.span.start_line <= symbol.span.start_line <= t.span.end_line
            ]
            if len(twins) == 1:
                twin_of[symbol.id] = twins[0].id
        kind_of = {s.id: s.kind for s in scip_symbols}
        tree_sitter_type = {(e.src, e.dst): e.edge_type for e in tree_sitter_edges}

        by_type: Counter[str] = Counter(e.edge_type for e in scip_edges)
        twins_by_types: Counter[tuple[str, str]] = Counter()
        for edge in scip_edges:
            src, dst = twin_of.get(edge.src), twin_of.get(edge.dst)
            if src is None or dst is None:
                continue
            other = tree_sitter_type.get((src, dst))
            if other is not None:
                twins_by_types[(edge.edge_type, other)] += 1

        measured = {
            "scip_edges": len(scip_edges),
            "calls": by_type["calls"],
            "references": by_type["references"],
            "field_target_references": sum(
                1 for e in scip_edges if kind_of.get(e.dst) == "field" and e.edge_type == "references"
            ),
            "twins": sum(twins_by_types.values()),
            "twins_calls_calls": twins_by_types[("calls", "calls")],
            "twins_references_calls": twins_by_types[("references", "calls")],
            "twins_references_references": twins_by_types[("references", "references")],
            "twins_references_instantiates": twins_by_types[("references", "instantiates")],
        }
        # (the post-fold key is pinned by the merge-pass test below)
        assert measured == {k: AARDVARK_DNS_CALL_SITE_TALLY[k] for k in measured}
        # Every callable-target edge is a call, and only those are.
        callable_kinds = {"function", "method", "constructor"}
        assert all(
            (e.edge_type == "calls") == (kind_of.get(e.dst) in callable_kinds) for e in scip_edges
        )
        assert set(twins_by_types) == {
            ("calls", "calls"), ("references", "calls"),
            ("references", "references"), ("references", "instantiates"),
        }


def _tree_sitter_arm() -> tuple[list[Symbol], list, dict[str, str]]:
    """The live tree-sitter arm on the committed crate, with its AnalysisRun dict."""
    result = analyze_rust(aardvark_dns_crate_root())
    assert result.run is not None
    tree_sitter = [s for s in result.symbols if s.path.startswith("src/") or s.path == "build.rs"]
    for symbol in tree_sitter:
        symbol.origin_run_id = symbol.origin_run_id or result.run.execution_id
    return tree_sitter, list(result.edges), {"execution_id": result.run.execution_id, "pass": "rust"}


def _merge_as_the_pipeline_does(symbols: list, edges: list, runs: list, **more: Any) -> Any:
    """The merge pass and, as the survey does right after it, the removal of
    every stub that waited for a type backend and that none named
    (``awaits_backend``). No site table is given in this file, so none is
    named and the edge counts are those of the calls the syntax arm states."""
    report = merge_producer_records(symbols, edges, runs, **more)
    drop_stubs_no_backend_named(edges)
    return report


def _both_arms() -> tuple[list[Symbol], list, list[dict[str, str]]]:
    """The live tree-sitter arm plus the recorded SCIP arm, with the two
    AnalysisRun dicts the merge pass reads producers from."""
    tree_sitter, tree_sitter_edges, tree_sitter_run = _tree_sitter_arm()
    scip_symbols, scip_edges = translate_scip_to_hg(
        aardvark_dns_index_bytes(), _read_crate_file, run_id="scip-run",
    )
    runs = [
        tree_sitter_run,
        {"execution_id": "scip-run", "pass": "rust_analyzer"},
    ]
    symbols = tree_sitter + scip_symbols
    # What ``run_all_analyzers`` does to every producer's symbols before the
    # merge pass sees them (WI-paluk): tree-sitter's struct/enum/trait carry
    # their stable_id from this backstop, not from rust.py (WI-rihob).
    populate_kind_stable_ids(symbols)
    return symbols, tree_sitter_edges + scip_edges, runs


def _two_arm_artifact(policy: "ArbitrationPolicy | None" = None) -> dict:
    """Both arms through the merge pass, edge dedup, the resolution verdict
    and same-site supersession — the pipeline stages the backend-agreement
    instrument reads — as one artifact dict of ``to_dict()`` records. The
    committed ``docs/audits/0019`` table is this dict through
    ``hypergumbo backend-agreement``; regenerate it with
    ``scripts/regenerate-backend-agreement-table`` (which calls this).
    ``policy`` is the WI-hukuf arbitration policy; None is the built-in.

    The dedup is the survey's own, self-loop removal included (WI-vosop):
    without it three tree-sitter self-loops read as one-sided calls a live
    survey never has. Two survey stages stay out by design, and bound what
    the edge rows describe: the orchestrator's FILE nodes (so no ``imports``
    edge and no module-level call has a source here) and the survey's
    sorted file order (WI-lirik's order-dependent Rust binding)."""
    from hypergumbo_core.arbitration import BUILTIN_POLICY

    policy = policy or BUILTIN_POLICY
    symbols, edges, runs = _both_arms()
    _merge_as_the_pipeline_does(symbols, edges, runs, policy=policy)  # appends its own run to ``runs``
    edges = deduplicate_edges(edges, remove_self_loops=True)
    ids = {s.id for s in symbols}
    for edge in edges:
        edge.is_resolved = edge.dst in ids
    demote_superseded_stubs(symbols, edges, policy=policy)
    # As finalize does next (ADR-0057 §14.2): the answered stubs leave the
    # edge list, with the placeholders only they pointed at, and are kept in
    # ``superseded_stubs``, where the instrument counts them.
    retired, placeholders = retire_answered_stubs(symbols, edges)
    return {
        "analysis_runs": runs,
        "nodes": [s.to_dict() for s in symbols],
        "edges": [e.to_dict() for e in edges],
        "superseded_stubs": {
            "edges": [e.to_dict() for e in retired],
            "nodes": [s.to_dict() for s in placeholders],
        },
    }


class TestTheHarnessRunsWhatASurveyRunsBeforeTheMerge:
    """A survey fills a missing ``stable_id`` by kind at the orchestrator
    chokepoint (``populate_kind_stable_ids``), BEFORE the merge pass, and the
    harness must too. Without that step the tree-sitter arm's 10 structs,
    3 enums and 1 trait would reach the merge with no ``stable_id``, and the
    0019 table would read 14 one-sided to ``rust_analyzer``, which a live
    survey of this crate does not reproduce (0 / 150 / 0 / 0) (WI-paluk)."""

    def test_the_declaration_kinds_carry_the_backstop_id(self) -> None:
        from hypergumbo_core.analyze.base import make_declaration_stable_id

        symbols, _edges, _runs = _both_arms()
        declarations = [s for s in symbols if s.origin == ["rust"] and s.kind in {"struct", "enum", "trait"}]
        assert Counter(s.kind for s in declarations) == {"struct": 10, "enum": 3, "trait": 1}  # reach
        assert all(
            s.stable_id == make_declaration_stable_id(s.kind, "rust", s.path, s.name) for s in declarations
        ), [(s.kind, s.name, s.stable_id) for s in declarations if not s.stable_id]

    def test_no_arm_reaches_the_merge_without_a_stable_id(self) -> None:
        symbols, _edges, _runs = _both_arms()
        assert symbols and [s for s in symbols if s.stable_id is None] == []


class TestTheMergePassOnBothArms:
    """The merge pass on committed input (WI-kokiz): it folds exactly the
    150 declarations the anchors pair, leaves the 19 SCIP-only records and
    no tree-sitter-only record, stamps both producers on every merged
    record, and rewires the edges so the shared call sites collapse."""

    def test_the_pass_folds_the_paired_declarations(self) -> None:
        symbols, edges, runs = _both_arms()
        before = len(symbols)
        report = _merge_as_the_pipeline_does(symbols, edges, runs)
        assert len(report.merged) == AARDVARK_DNS_PAIRING["paired"]
        assert report.ambiguous == []
        assert before - len(symbols) == AARDVARK_DNS_PAIRING["paired"]
        by_origin = Counter(tuple(s.origin) for s in symbols)
        assert by_origin[("rust", "scip")] == AARDVARK_DNS_PAIRING["paired"]
        assert by_origin[("scip",)] == (
            AARDVARK_DNS_PAIRING["scip_definitions"] - AARDVARK_DNS_PAIRING["paired"]
        )
        assert by_origin[("rust",)] == 0  # no tree-sitter-only leftover
        assert runs[-1]["pass"] == "producer-merge"

    def test_merged_records_carry_the_provenance_slot(self) -> None:
        """Every merged record says who holds each value (WI-binis). On this
        producer pair the span (token vs item) is contested on all but the 2
        unit enum variants, the stable_id (moniker hash vs rust.py's) on all
        150. Kind is contested on none: the 15 const items are ``const`` on
        both arms (stable-id v15)."""
        symbols, edges, runs = _both_arms()
        _merge_as_the_pipeline_does(symbols, edges, runs)
        merged = [s for s in symbols if s.origin == ["rust", "scip"]]
        assert len(merged) == AARDVARK_DNS_PAIRING["paired"]
        assert all(s.attribution is not None and s.alternatives is not None for s in merged)
        span_contested = [s for s in merged if "span" in s.alternatives]
        assert len(span_contested) == AARDVARK_DNS_AGREEMENT_TALLY["span_alternatives"]
        assert all(s.attribution["span"] == ["rust"] for s in span_contested)
        # The two unit enum variants: both arms span the bare name, so they agree.
        assert all(
            s.kind == "field" and s.attribution["span"] == ["rust", "rust_analyzer"]
            for s in merged if "span" not in s.alternatives
        )
        id_contested = [s for s in merged if "stable_id" in s.alternatives]
        assert len(id_contested) == AARDVARK_DNS_AGREEMENT_TALLY["stable_id_alternatives"]
        assert all(s.attribution["stable_id"] == ["rust"] for s in id_contested)
        assert [s for s in merged if "kind" in s.alternatives] == []
        assert all(s.attribution["kind"] == ["rust", "rust_analyzer"] for s in merged)
        consts = [s for s in merged if s.kind == "const"]
        assert len(consts) == AARDVARK_DNS_AGREEMENT_TALLY["const_on_both"]
        assert all(s.attribution is None for s in symbols if s.origin == ["scip"])

    def test_merged_records_carry_the_item_span_and_the_moniker(self) -> None:
        symbols, edges, runs = _both_arms()
        _merge_as_the_pipeline_does(symbols, edges, runs)
        merged = [s for s in symbols if s.origin == ["rust", "scip"]]
        callables = [s for s in merged if s.kind in ("function", "method")]
        assert callables and any(s.span.end_line > s.span.start_line for s in callables)
        assert all("scip_symbol" in (s.meta or {}) for s in merged)
        assert all(s.origin_run_id == runs[-1]["execution_id"] for s in merged)
        assert all("item_span" not in (s.meta or {}) for s in symbols)  # the carrier is spent

    def test_a_scip_only_record_is_spanned_over_its_item(self) -> None:
        """On committed input (INV-lodum): of the 19 SCIP-only records, the
        three whose Definition encloses more than its name (two inline
        ``mod tests`` and the function-local ``static DNSBACKEND``) take the
        recorded ``enclosing_range``; the 16 file-level modules, whose name
        already spans the file, are unchanged."""
        symbols, edges, runs = _both_arms()
        report = _merge_as_the_pipeline_does(symbols, edges, runs)
        left = [s for s in symbols if s.origin == ["scip"]]
        assert len(left) == AARDVARK_DNS_PAIRING["scip_definitions"] - AARDVARK_DNS_PAIRING["paired"]
        assert sorted(
            (s.path, s.name, s.span.start_line, s.span.end_line) for s in left if s.id in report.respanned
        ) == [
            ("src/server/serve.rs", "DNSBACKEND", 289, 291),
            ("src/server/serve.rs", "tests", 488, 619),
            ("src/test/test.rs", "tests", 3, 476),
        ]
        assert len(report.respanned) == 3
        # Rewired like a fold: the references reach the new ids, none the old.
        old = {before for before, after in report.id_remap.items() if after in report.respanned}
        assert sum(1 for e in edges if {e.src, e.dst} & set(report.respanned)) == 12
        assert [e for e in edges if {e.src, e.dst} & old] == []

    def test_no_two_records_share_a_stable_id_after_the_merge(self) -> None:
        """On committed input (INV-kutid). The recording is the producer's own
        evidence (rust-analyzer logs "Duplicate symbol: ... crate/"): the
        lib, bin and build-script roots of aardvark-dns define ``crate/``
        under one moniker. Hashed by moniker alone, the three SCIP-only roots
        would share ``sha256:fe9021ce48cd040c`` -- one cross-file group, which
        the within-file splitter cannot reach. Path-anchored, the run has none."""
        from hypergumbo_core.spec_validator import compute_stable_id_stats

        symbols, edges, runs = _both_arms()
        _merge_as_the_pipeline_does(symbols, edges, runs)
        roots = sorted(s.path for s in symbols if s.origin == ["scip"] and s.name == "crate")
        assert roots == ["build.rs", "src/lib.rs", "src/main.rs"]
        assert len({s.stable_id for s in symbols if s.origin == ["scip"] and s.name == "crate"}) == 3
        stats = compute_stable_id_stats(symbols)
        assert (stats["collision_groups"], stats["collided_symbols"]) == (0, 0)

    def test_shared_call_sites_are_folded_and_corroborated(self) -> None:
        """WI-kokiz folds the endpoints; WI-binis folds the agreeing edges in
        the same pass (§11) and combines their confidence (§13): every one of
        the shared call and reference keys becomes ONE edge, corroborated at 0.95 because
        the two arms reached it by distinct pathways, both originals kept."""
        symbols, edges, runs = _both_arms()
        # The calls the syntax arm STATES: a stub that only waits for a
        # backend is removed after the merge, named by no site table here.
        tree_sitter_edges = [e for e in edges if e.origin == ["rust"]
                             and not (e.meta or {}).get("awaits_backend")]
        scip_edges = [e for e in edges if e.origin == ["scip"]]
        separately = len(deduplicate_edges(tree_sitter_edges)) + len(deduplicate_edges(scip_edges))
        report = _merge_as_the_pipeline_does(symbols, edges, runs)
        # No edge still names a folded id (external targets are not symbols
        # yet — the orchestrator synthesises those stubs later — so the test
        # is "nothing dangles on a dropped id", not "every endpoint exists").
        dropped = set(report.id_remap)
        assert not any(e.src in dropped or e.dst in dropped for e in edges)
        shared_calls = AARDVARK_DNS_CALL_SITE_TALLY["shared_call_keys_after_fold"]
        shared = shared_calls + AARDVARK_DNS_CALL_SITE_TALLY["shared_reference_keys_after_fold"]
        assert report.edges_folded == AARDVARK_DNS_CALL_SITE_TALLY["edges_absorbed_by_fold"]
        assert report.corroborated == shared  # every survivor corroborated
        folded = [e for e in edges if e.origin == ["rust", "scip"]]
        assert len(folded) == shared
        assert Counter(e.edge_type for e in folded) == {
            "calls": shared_calls, "references": shared - shared_calls,
        }
        assert all(e.confidence == 0.95 and e.confidence_source == "corroborated" for e in folded)
        assert all(e.attribution["confidence"] == ["rust", "rust_analyzer"] for e in folded)
        assert all(
            {a["origin"][0] for a in e.alternatives["confidence"]} == {"rust", "rust_analyzer"}
            for e in folded
        )
        assert all(e.evidence_type.startswith("ast_") for e in folded)  # categorical: incumbent
        assert separately - len(deduplicate_edges(edges)) == shared
        assert all(e.attribution is None for e in edges if e.origin in (["rust"], ["scip"]))


class TestTheAgreementInstrumentOnBothArms:
    """ADR-0057 §5 (WI-dajif): the instrument reads the artifact's own
    provenance, so on the recorded fixture it must reproduce the merge
    pass's numbers — and the committed docs/audits/0019 table must be what
    the instrument says today."""

    def test_the_instrument_reproduces_the_merge_pass(self) -> None:
        from hypergumbo_core.backend_agreement import measure_backend_agreement

        [report] = measure_backend_agreement(_two_arm_artifact())
        assert report.language == "rust" and report.producers == ["rust", "rust_analyzer"]
        assert report.merged_nodes == AARDVARK_DNS_PAIRING["paired"]
        assert report.nodes == AARDVARK_DNS_PAIRING["scip_definitions"]
        assert {k: row["paired"] for k, row in report.pairing.items() if row["paired"]} == AARDVARK_DNS_PAIRED_PER_CATEGORY
        assert {k: row["rust_analyzer"] for k, row in report.pairing.items() if row["rust_analyzer"]} == AARDVARK_DNS_SCIP_ONLY_PER_CATEGORY
        assert all(row["rust"] == 0 for row in report.pairing.values())
        assert {
            a.attribute: (a.agree, a.disagree, a.only["rust"], a.only["rust_analyzer"]) for a in report.attributes
        } == AARDVARK_DNS_ATTRIBUTE_AGREEMENT
        assert {(e.edge_type, e.resolved): (e.both, e.only["rust"], e.only["rust_analyzer"]) for e in report.edges} == AARDVARK_DNS_EDGE_OVERLAP
        assert report.corroborated_edges == (
            AARDVARK_DNS_CALL_SITE_TALLY["shared_call_keys_after_fold"]
            + AARDVARK_DNS_CALL_SITE_TALLY["shared_reference_keys_after_fold"]
        )
        assert report.superseded_edges == AARDVARK_DNS_CALL_SITE_TALLY["superseded_stubs"]
        by_attr = {a.attribute: a for a in report.attributes}
        assert by_attr["kind"].shapes == []
        # No shapes, because there is no contest. The SCIP arm declares it
        # computes no exportedness, so its dataclass-default False is not a
        # candidate and the attribute is one-sided to the incumbent (INV-huboz).
        assert by_attr["is_exported"].shapes == []
        assert (by_attr["is_exported"].agree, by_attr["is_exported"].disagree) == (0, 0)
        assert by_attr["is_exported"].only == {"rust": 150, "rust_analyzer": 0}

    def test_a_per_attribute_preference_for_scip_moves_only_its_row(self) -> None:
        """On the recorded fixture, preferring the SCIP arm for one attribute
        changes which value that attribute carries and nothing else
        (WI-hukuf). `kind` is uncontested since stable-id v15, so preferring
        SCIP for it moves nothing at all; `name` is contested on 65 records,
        so preferring SCIP for it flips exactly that row's shapes. Every
        count row, the pairing and the edge overlap stay the built-in numbers."""
        from hypergumbo_core.arbitration import ArbitrationPolicy
        from hypergumbo_core.backend_agreement import measure_backend_agreement

        def report_for(attribute: str) -> Any:
            policy = ArbitrationPolicy(prefer_by_attribute={attribute: ("scip",)})
            [report] = measure_backend_agreement(_two_arm_artifact(policy))
            rows = {a.attribute: (a.agree, a.disagree, a.only["rust"], a.only["rust_analyzer"]) for a in report.attributes}
            assert rows == AARDVARK_DNS_ATTRIBUTE_AGREEMENT  # counts do not move: only which value is carried
            assert {k: row["paired"] for k, row in report.pairing.items() if row["paired"]} == AARDVARK_DNS_PAIRED_PER_CATEGORY
            assert {(e.edge_type, e.resolved): (e.both, e.only["rust"], e.only["rust_analyzer"]) for e in report.edges} == AARDVARK_DNS_EDGE_OVERLAP
            return {a.attribute: a.shapes for a in report.attributes}

        [builtin] = measure_backend_agreement(_two_arm_artifact())
        builtin_shapes = {a.attribute: a.shapes for a in builtin.attributes}
        assert report_for("kind") == builtin_shapes
        by_name = report_for("name")
        assert {k: v for k, v in by_name.items() if k != "name"} == {
            k: v for k, v in builtin_shapes.items() if k != "name"
        }
        assert builtin_shapes["name"] and sorted(by_name["name"]) == sorted(
            (alternative, carried, n) for carried, alternative, n in builtin_shapes["name"]
        )

    def test_the_committed_table_is_what_the_instrument_says(self) -> None:
        import re

        from hypergumbo_core.audit_findings import declared_kind
        from hypergumbo_core.backend_agreement import measure_backend_agreement

        doc = Path(__file__).resolve().parents[3] / "docs" / "audits" / "0019-backend-agreement-rust-aardvark-dns.md"
        if not doc.exists():
            pytest.skip("docs/audits/ not present (isolated package run)")
        assert declared_kind(doc) == "backend_agreement"
        text = doc.read_text()
        [report] = measure_backend_agreement(_two_arm_artifact())
        for key, value in (("nodes", report.nodes), ("merged_nodes", report.merged_nodes),
                           ("corroborated_edges", report.corroborated_edges),
                           ("superseded_edges", report.superseded_edges)):
            assert re.search(rf"^    {key}: {value}$", text, re.MULTILINE), f"{key}: {value} not in the committed table"
        for attribute, (agree, disagree, rust_only, scip_only) in AARDVARK_DNS_ATTRIBUTE_AGREEMENT.items():
            assert f"| `{attribute}` | {agree} | {disagree} | {rust_only} | {scip_only} |" in text
        # The pairing and edge rows are checked too, so a stale row in the
        # committed table fails here instead of drifting from what the
        # instrument says (WI-vosop).
        assert report.pairing and report.edges  # reach
        for kind, row in report.pairing.items():
            assert f"| `{kind}` | {row['paired']} | {row['rust']} | {row['rust_analyzer']} |" in text, kind
        for edge in report.edges:
            target = "in-repo" if edge.resolved else "external"
            assert (f"| `{edge.edge_type}` | {target} | {edge.both} | {edge.only['rust']}"
                    f" | {edge.only['rust_analyzer']} |") in text, edge.edge_type


class TestSameSiteSupersessionOnBothArms:
    def test_only_the_same_callee_is_superseded(self) -> None:
        """The resolution verdict is imitated as finalize does it
        (a dst that is a real node -> resolved, else a stub), then the rule
        runs. The stubs SCIP's resolved edge answers at the same site and
        callee are superseded; those that share a line and type with a
        resolved call to a DIFFERENT callee stay (WI-lihis). The counts are
        the recorded module's; since ADR-0064 the tree-sitter arm reports
        cross-file calls as stubs, so `Result::wrap` is one superseder among
        several. No stub here is answered at only some of its call lines
        (`wrap` in `parse_resolv_conf` was, at one of two, while a call whose
        name is written below its first line was not met), so none is split."""
        symbols, edges, runs = _both_arms()
        _merge_as_the_pipeline_does(symbols, edges, runs)
        edges = deduplicate_edges(edges)
        ids = {s.id for s in symbols}
        for edge in edges:
            edge.is_resolved = edge.dst in ids
        stubs = [e for e in edges if not e.is_resolved and e.edge_type == "calls"]
        assert len(stubs) == AARDVARK_DNS_CALL_SITE_TALLY["stub_calls"]
        before = {id(e): e.rank_score for e in edges}
        demoted = demote_superseded_stubs(symbols, edges)
        assert demoted == AARDVARK_DNS_CALL_SITE_TALLY["superseded_stubs"]
        stamped = [e for e in edges if "superseded_by" in (e.meta or {})]
        assert len(stamped) == demoted
        # The records added are the marked parts of the stubs that were split.
        split_off = [e for e in edges if id(e) not in before]
        assert len(edges) == len(before) + len(split_off)
        assert split_off == []
        assert all(e in stamped for e in split_off)
        rank_before = lambda e: before.get(id(e), e.confidence)  # noqa: E731 - a part starts from its stub's confidence
        by_id = {e.id: e for e in edges}
        name_of = {s.id: s.name for s in symbols}
        for stub in stamped:
            superseder = by_id[stub.meta["superseded_by"]]
            assert superseder.is_resolved and superseder.edge_type == "calls"
            # Same callee by its last segment, never a co-located other one.
            assert name_of[superseder.dst].rsplit("::", 1)[-1] == (
                stub.meta["callee_name"].rsplit("::", 1)[-1]
            )
            assert stub.meta["superseded_by_origin"] == ["scip"]  # only the type-aware arm resolved it
            assert stub.confidence == rank_before(stub) or stub.rank_score == pytest.approx(
                (rank_before(stub) or stub.confidence) * SUPERSEDED_STUB_RANK_FACTOR
            )
        # Everything else keeps its rank_score, the open part of a split stub included.
        assert all(
            e.rank_score == before[id(e)] for e in edges if "superseded_by" not in (e.meta or {})
        )
        # The co-located different-callee sites are counted the way the ADR note states them.
        from hypergumbo_core.ir import _edge_call_lines
        site = {}
        for r in (e for e in edges if e.is_resolved):
            for ln in _edge_call_lines(r):
                site.setdefault((r.src, ln, r.edge_type), []).append(r)
        co_located = 0
        for stub in stubs:
            hits = [r for ln in _edge_call_lines(stub) for r in site.get((stub.src, ln, "calls"), [])]
            if hits and "superseded_by" not in (stub.meta or {}):
                co_located += 1
        assert co_located == AARDVARK_DNS_CALL_SITE_TALLY["co_located_same_type_not_superseded"]


def _call_stubs_after_the_linkers(*, second_backend: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    """Unresolved call stubs by id, and every edge by id, after the stages a
    survey runs between the analyzers and the marking: the merge pass (with
    the recorded arm only), every registered linker through
    ``run_all_linkers`` (which applies what a linker states as consumed),
    edge dedup, the resolution verdict and ``demote_superseded_stubs``.

    ``hypergumbo_core.cli`` is imported for its side effect: it is the module
    that imports every linker, so the registry holds what a survey's holds."""
    import hypergumbo_core.cli
    from hypergumbo_core.linkers.registry import LinkerContext, run_all_linkers

    if second_backend:
        symbols, edges, runs = _both_arms()
        _merge_as_the_pipeline_does(symbols, edges, runs)
    else:
        symbols, edges, _run = _tree_sitter_arm()
        populate_kind_stable_ids(symbols)
    ids = {s.id for s in symbols}
    for edge in edges:
        edge.is_resolved = edge.dst in ids
    context = LinkerContext(
        repo_root=Path(aardvark_dns_crate_root()), symbols=symbols, edges=edges,
        detected_languages={"rust"},
    )
    for _name, linked in run_all_linkers(context):
        symbols.extend(linked.symbols)
        edges.extend(linked.edges)
    edges = deduplicate_edges(edges, remove_self_loops=True)
    ids = {s.id for s in symbols}
    for edge in edges:
        edge.is_resolved = edge.dst in ids
    demote_superseded_stubs(symbols, edges)
    stubs = {e.id: e for e in edges if not e.is_resolved and e.edge_type == "calls"}
    return stubs, {e.id: e for e in edges}


def _is_marked(stub: Any) -> bool:
    return "superseded_by" in (stub.meta or {})


class TestWhatTheTreeSitterRunMarksTheTwoBackendRunMarks:
    """ADR-0057 §14.1, the stated channel, on recorded producer input.

    The tree-sitter arm leaves a method call on a receiver typed by an
    in-crate path as a stub that states the path. Alone, the inherited-calls
    linker resolves it and its edge names the stub. With the recorded SCIP
    arm the resolved edge is already there, the linker mints none, and the
    stub is marked only because the linker states the consumption on it."""

    def test_no_stub_marked_by_one_backend_is_left_unmarked_by_two(self) -> None:
        alone, _ = _call_stubs_after_the_linkers(second_backend=False)
        both, _ = _call_stubs_after_the_linkers(second_backend=True)
        marked_alone = {stub_id for stub_id, stub in alone.items() if _is_marked(stub)}
        assert marked_alone, "the recording holds no stub the linkers resolve: this checks nothing"
        assert marked_alone <= set(both), "a stub id differs between the two runs"
        assert sorted(i for i in marked_alone if not _is_marked(both[i])) == []

    def test_the_recording_exercises_the_stated_channel(self) -> None:
        """Some stub is marked through ``consumed_by`` against the recorded
        arm's edge: without one, the test above would pass with the channel
        removed."""
        both, edges = _call_stubs_after_the_linkers(second_backend=True)
        stated = [stub for stub in both.values() if (stub.meta or {}).get("consumed_by")]
        assert stated
        for stub in stated:
            assert _is_marked(stub)
            held = edges[stub.meta["superseded_by"]]
            assert held.is_resolved and held.src == stub.src and held.edge_type == stub.edge_type
            assert held.dst in stub.meta["consumed_by"].values()
        assert any(stub.meta["superseded_by_origin"] == ["scip"] for stub in stated)


class TestTheArmStampsWhatItDeclares:
    def test_every_translated_record_carries_the_declared_origin(self) -> None:
        """The declaration is checked against the emission (INV-gabak).

        This arm registers as ``rust_analyzer`` and declares
        ``emits_origin="scip"``, because the SCIP translation it delegates to
        is shared with the Python arm and is a pass in its own right
        (ADR-0044, ``catalog._SYNTHETIC_PASS_IDS``). ADR-0057 §14's origin
        condition joins ``Edge.origin`` back to the registry through that
        declaration, so a declaration nothing checks would be a claim in a
        costume — the rule would silently stop recognising this producer.
        """
        ensure_discovered()
        analyzer = get_analyzer("rust_analyzer")
        assert analyzer is not None and analyzer.emits_origin == "scip"
        symbols, edges = translate_scip_to_hg(
            aardvark_dns_index_bytes(), _read_crate_file,
        )
        assert symbols and edges  # an empty translation would pass vacuously
        emitted = {o for r in (*symbols, *edges)
                   for o in ([r.origin] if isinstance(r.origin, str) else r.origin)}
        assert emitted == {analyzer.emits_origin}
