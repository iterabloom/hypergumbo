# SPDX-License-Identifier: AGPL-3.0-or-later
"""ADR-0057 §12: the two Go arms on the recorded scip-go 0.2.10 output.

The syntax arm is the live ``go`` analyzer; the SCIP arm is the committed
recording of the real producer through this package's translation. Nothing
here derives the SCIP arm from the syntax arm's records. What is pinned: the
recording is what its module says, the declared anchors pair every
syntax-arm record, the merge pass and the backend-agreement instrument
reproduce the recorded tallies, and the number this backend exists for:
seven calls on a receiver the syntax arm could not type go in, and one
comes out still open.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Optional

from hypergumbo_core.analyze.base import populate_kind_stable_ids
from hypergumbo_core.analyze.merge_producers import merge_producer_records
from hypergumbo_core.analyze.registry import MergeAnchor, ensure_discovered, get_analyzer
from hypergumbo_core.backend_agreement import measure_backend_agreement
from hypergumbo_core.finalize import demote_superseded_stubs
from hypergumbo_core.ir import Symbol, deduplicate_edges
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.descriptor import is_local_symbol
from hypergumbo_core.scip.index import symbol_information_kind_values
from hypergumbo_lang_mainstream.go import analyze_go
from hypergumbo_lang_scip_go.modules import place_module
from hypergumbo_lang_scip_go.translate import translate_scip_go_to_hg

from recorded_scip_go_0_2_10 import (
    PRODUCER_VERSION,
    SAMPLE_MODULE_ABSORBED,
    SAMPLE_MODULE_ATTRIBUTE_AGREEMENT,
    SAMPLE_MODULE_CORROBORATED,
    SAMPLE_MODULE_COUNTS,
    SAMPLE_MODULE_EDGE_OVERLAP,
    SAMPLE_MODULE_EXTERNAL_FOLDS,
    SAMPLE_MODULE_MODULE_LESS_STUBS,
    SAMPLE_MODULE_PAIRING,
    SAMPLE_MODULE_PATHS,
    SAMPLE_MODULE_SUPERSEDED,
    sample_module_index_bytes,
    sample_module_root,
    sample_tools_index_bytes,
)

KINDS = symbol_information_kind_values()


def _index(raw: bytes) -> scip_pb2.Index:
    index = scip_pb2.Index()
    index.ParseFromString(raw)
    return index


def _globals(index: scip_pb2.Index) -> list:
    return [info for document in index.documents for info in document.symbols
            if not is_local_symbol(info.symbol)]


class TestTheRecordingIsWhatItSays:
    def test_producer_roots_and_documents(self) -> None:
        root, tools = _index(sample_module_index_bytes()), _index(sample_tools_index_bytes())
        for index in (root, tools):
            assert (index.metadata.tool_info.name, index.metadata.tool_info.version) == ("scip-go", PRODUCER_VERSION)
            assert {document.language for document in index.documents} == {"go"}
            assert {document.position_encoding for document in index.documents} == {
                scip_pb2.PositionEncoding.Value("UTF8CodeUnitOffsetFromLineStart")}
            assert len(index.external_symbols) == 0
        assert root.metadata.project_root == "file:///sample_module"
        assert tools.metadata.project_root == "file:///sample_module/tools"
        assert len(root.documents) == SAMPLE_MODULE_COUNTS["documents"]
        assert len(tools.documents) == SAMPLE_MODULE_COUNTS["tools_documents"]

    def test_every_indexed_document_is_a_committed_file_and_vice_versa(self) -> None:
        base = sample_module_root()
        on_disk = {path.relative_to(base).as_posix() for path in base.rglob("*.go")}
        indexed = {d.relative_path for d in _index(sample_module_index_bytes()).documents}
        indexed |= {f"tools/{d.relative_path}" for d in _index(sample_tools_index_bytes()).documents}
        assert on_disk == indexed  # each index names its files from its own module's root

    def test_every_symbol_declares_a_kind_and_an_interfaces_methods_have_their_own(self) -> None:
        root, tools = _globals(_index(sample_module_index_bytes())), _globals(_index(sample_tools_index_bytes()))
        assert (len(root), len(tools)) == (SAMPLE_MODULE_COUNTS["global_symbols"], SAMPLE_MODULE_COUNTS["tools_global_symbols"])
        assert all(info.kind != 0 for info in (*root, *tools))
        assert sum(info.kind == KINDS["Package"] for info in root) == SAMPLE_MODULE_COUNTS["package_symbols"]
        assert sum(info.kind == KINDS["Package"] for info in tools) == SAMPLE_MODULE_COUNTS["tools_package_symbols"]
        listed = [info.symbol for info in root if info.kind == KINDS["MethodSpecification"]]
        assert len(listed) == SAMPLE_MODULE_COUNTS["method_specifications"]
        assert all(symbol.endswith(("Keeper#Put.", "Keeper#Get.")) for symbol in listed)

    def test_positions_are_in_the_typed_fields_only(self) -> None:
        index = _index(sample_module_index_bytes())
        assert all(len(occurrence.range) == 0 for document in index.documents for occurrence in document.occurrences)

    def test_what_the_index_says_of_outside_members(self) -> None:
        index = _index(sample_module_index_bytes())
        referenced = {o.symbol.split(" ", 4)[-1] for d in index.documents for o in d.occurrences}
        assert "io/Writer#Write." in referenced  # an outside interface's method, written like a field
        assert "testing/common#Fatalf()." in referenced  # the declaring type, not testing.T
        assert not any("Error" in symbol for symbol in referenced)  # err.Error() has no occurrence

    def test_a_reference_across_the_two_modules_carries_the_version_the_run_was_given(self) -> None:
        tools = _index(sample_tools_index_bytes())
        into_root = {o.symbol.split(" ")[3] for d in tools.documents for o in d.occurrences
                     if o.symbol.startswith("scip-go gomod example.com/sample ")}
        assert into_root == {"0"}


def _joined() -> bytes:
    return (place_module(sample_module_index_bytes(), "", SAMPLE_MODULE_PATHS)
            + place_module(sample_tools_index_bytes(), "tools", SAMPLE_MODULE_PATHS))


def _read(path: str) -> Optional[bytes]:
    target = sample_module_root() / path
    return target.read_bytes() if target.is_file() else None


def _scip_arm() -> tuple[list[Symbol], list]:
    return translate_scip_go_to_hg(_joined(), run_id="scip-run", read_source=_read)


def _anchors() -> tuple[MergeAnchor, MergeAnchor]:
    ensure_discovered()
    incumbent, scip = get_analyzer("go"), get_analyzer("scip_go")
    assert incumbent is not None and scip is not None
    assert isinstance(incumbent.merge, MergeAnchor) and isinstance(scip.merge, MergeAnchor)
    return incumbent.merge, scip.merge


def _syntax_arm() -> tuple[list[Symbol], list, str]:
    result = analyze_go(sample_module_root())
    assert result.run is not None
    root = sample_module_root()
    for symbol in result.symbols:
        if Path(symbol.path).is_absolute():
            symbol.path = Path(symbol.path).relative_to(root).as_posix()
        symbol.origin_run_id = symbol.origin_run_id or result.run.execution_id
    return list(result.symbols), list(result.edges), result.run.execution_id


class TestTheDeclaredAnchorsPairTheRecording:
    def test_pairing_under_the_declared_rule(self) -> None:
        incumbent, scip_anchor = _anchors()
        scip_symbols, _ = _scip_arm()
        syntax, _, _ = _syntax_arm()
        by_key: dict[tuple[str, str], list[Symbol]] = {}
        for symbol in syntax:
            by_key.setdefault((symbol.path, incumbent.name_key(symbol.name)), []).append(symbol)
        paired = ambiguous = 0
        unpaired: Counter[str] = Counter()
        kinds_agree: Counter[bool] = Counter()
        for symbol in scip_symbols:
            twins = [t for t in by_key.get((symbol.path, scip_anchor.name_key(symbol.name)), [])
                     if t.span.start_line <= symbol.span.start_line <= t.span.end_line]
            if len(twins) == 1:
                paired += 1
                kinds_agree[symbol.kind == twins[0].kind] += 1
            elif twins:
                ambiguous += 1
            else:
                unpaired[symbol.kind] += 1
        assert {"scip_symbols": len(scip_symbols), "paired": paired, "ambiguous": ambiguous,
                "unpaired": dict(unpaired)} == SAMPLE_MODULE_PAIRING
        assert kinds_agree == Counter({True: 18})  # the Go arms agree on kind
        # And nothing of the syntax arm's is left without a twin.
        scip_keys = {(s.path, scip_anchor.name_key(s.name)) for s in scip_symbols}
        assert [s.name for s in syntax if (s.path, incumbent.name_key(s.name)) not in scip_keys] == []

    def test_the_recording_is_not_the_syntax_arms_output_in_disguise(self) -> None:
        scip_symbols, _edges = _scip_arm()
        assert all("scip_symbol" in (s.meta or {}) for s in scip_symbols)
        assert all(s.span.start_line == s.span.end_line for s in scip_symbols)  # identifier tokens


def _two_arm_artifact() -> tuple[dict, list[Symbol], list]:
    syntax, syntax_edges, run_id = _syntax_arm()
    scip_symbols, scip_edges = _scip_arm()
    symbols = syntax + scip_symbols
    # What ``run_all_analyzers`` does to every producer's symbols before the
    # merge pass sees them.
    populate_kind_stable_ids(symbols)
    edges = syntax_edges + scip_edges
    runs = [{"execution_id": run_id, "pass": "go"}, {"execution_id": "scip-run", "pass": "scip_go"}]
    report = merge_producer_records(symbols, edges, runs)
    assert (len(report.merged), len(report.ambiguous), report.corroborated, report.external_folds) == (
        SAMPLE_MODULE_PAIRING["paired"], 0, SAMPLE_MODULE_CORROBORATED, SAMPLE_MODULE_EXTERNAL_FOLDS)
    edges = deduplicate_edges(edges)
    ids = {s.id for s in symbols}
    for edge in edges:
        edge.is_resolved = edge.dst in ids
    assert demote_superseded_stubs(symbols, edges) == SAMPLE_MODULE_SUPERSEDED
    artifact = {"analysis_runs": runs, "nodes": [s.to_dict() for s in symbols], "edges": [e.to_dict() for e in edges]}
    return artifact, symbols, edges


class TestWhatTheFoldActsOn:
    def test_the_syntax_arm_alone_emits_seven_module_less_stubs(self) -> None:
        _, syntax_edges, _ = _syntax_arm()
        stubs = [e for e in syntax_edges if e.edge_type == "calls" and e.dst.startswith("go:external:")]
        assert sorted((e.dst.split(":")[-2], e.line) for e in stubs) == SAMPLE_MODULE_MODULE_LESS_STUBS
        assert all(e.dst_ref is None for e in stubs)


class TestTheMergePassAndTheInstrumentOnBothArms:
    def test_the_instrument_reproduces_the_recorded_tallies(self) -> None:
        artifact, _, _ = _two_arm_artifact()
        [report] = measure_backend_agreement(artifact)
        assert report.producers == ["go", "scip_go"]
        assert {a.attribute: (a.agree, a.disagree, a.only["go"], a.only["scip_go"])
                for a in report.attributes} == SAMPLE_MODULE_ATTRIBUTE_AGREEMENT
        assert {(e.edge_type, e.resolved): (e.both, e.only["go"], e.only["scip_go"])
                for e in report.edges} == SAMPLE_MODULE_EDGE_OVERLAP
        assert sum(row["paired"] for row in report.pairing.values()) == SAMPLE_MODULE_PAIRING["paired"]
        assert {kind: row["scip_go"] for kind, row in report.pairing.items() if row["scip_go"]} == SAMPLE_MODULE_PAIRING["unpaired"]

    def test_seven_untyped_receivers_in_one_open_stub_out(self) -> None:
        """The number this backend exists for, on the recording. The syntax
        arm emits seven calls on a receiver it could not type. The SCIP arm
        resolves six of them in the tree (a method of ``Store`` reached
        through a variable, an interface or an embedded field), so each stub
        is superseded. The seventh is ``err.Error()``, a method of the
        built-in ``error``, which a scip-go index holds no symbol for."""
        _, _symbols, edges = _two_arm_artifact()
        calls = [e for e in edges if e.edge_type == "calls"]
        stubs = [e for e in calls if e.dst.startswith("go:external:")]
        still_open = [(e.dst.split(":")[-2], e.line) for e in stubs if "superseded_by" not in (e.meta or {})]
        assert still_open == [("Error", 33)]
        superseded = [e for e in stubs if "superseded_by" in (e.meta or {})]
        assert sorted((e.dst.split(":")[-2], e.line) for e in superseded) == [
            stub for stub in SAMPLE_MODULE_MODULE_LESS_STUBS if stub != ("Error", 33)]
        assert all(e.meta["superseded_by_origin"] == ["scip"] for e in superseded)

    def test_a_receiver_the_syntax_arm_typed_by_what_it_is_passed_gains_the_declaring_type(self) -> None:
        _, _symbols, edges = _two_arm_artifact()
        completed = sorted(
            (e.dst_ref.name, e.dst_ref.module_path) for e in edges
            if e.edge_type == "calls" and e.dst_ref and (e.attribution or {}).get("dst_ref"))
        assert completed == SAMPLE_MODULE_ABSORBED
        assert all(e.attribution["dst_ref"] == ["scip_go"] for e in edges if (e.attribution or {}).get("dst_ref"))


class TestTheArmStampsWhatItDeclares:
    def test_every_translated_record_carries_the_declared_origin(self) -> None:
        """The declaration is checked against the emission: this arm registers
        as ``scip_go`` and declares ``emits_origin="scip"``, the shared SCIP
        translation's own pass id, which ADR-0057 §14's origin condition
        joins ``Edge.origin`` back to the registry through."""
        ensure_discovered()
        analyzer = get_analyzer("scip_go")
        assert analyzer is not None and analyzer.emits_origin == "scip"
        symbols, edges = _scip_arm()
        assert symbols and edges  # an empty translation would pass vacuously
        emitted = {o for r in (*symbols, *edges)
                   for o in ([r.origin] if isinstance(r.origin, str) else r.origin)}
        assert emitted == {analyzer.emits_origin}
