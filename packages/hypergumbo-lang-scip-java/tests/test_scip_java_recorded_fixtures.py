# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-scip-java/src/hypergumbo_lang_scip_java/translate.py
"""ADR-0057 §12: the Java and Kotlin arms on the recorded scip-java 0.14.2 output.

The syntax arms are the live ``java`` and ``kotlin`` analyzers; the SCIP arm
is the committed recording of the real producer (a Maven sample and a Gradle
sample) through this package's translation. Nothing here derives the SCIP
arm from the syntax arms' records. What is pinned: the recordings are what
their module says; the translation emits the records and the ``calls``
edges the module lists, which were written from the SOURCE of the samples,
each call naming the overload or constructor the compiler chose; the
declared anchors pair every record both arms hold, and no record is claimed
twice; and the merge pass makes one node of each pair and loses none.
"""
from __future__ import annotations

import shutil
from collections import Counter
from pathlib import Path
from typing import Dict, List, Tuple

import pytest
from google.protobuf import unknown_fields

from hypergumbo_core.analyze.merge_producers import merge_producer_records
from hypergumbo_core.analyze.registry import MergeAnchor, ensure_discovered, get_analyzer
from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.read import read_index
from hypergumbo_lang_mainstream.java import analyze_java
from hypergumbo_lang_mainstream.kotlin import analyze_kotlin
from hypergumbo_lang_scip_java.translate import (
    drop_outside_calls_not_written_by_name,
    translate_scip_java_to_hg,
)

from recorded_scip_java_0_14_2 import (
    CALLS,
    CALLS_NOT_EMITTED,
    COUNTS,
    EDGE_COUNTS,
    INDEX_ONLY,
    LIBRARY_CALLS,
    MERGED_LIBRARY_CALLS,
    NOT_WRITTEN_BY_NAME,
    PAIRS_THAT_DISAGREE,
    PAIRING,
    PRODUCER_VERSION,
    SAMPLES,
    SYMBOLS,
    sample_index_bytes,
    sample_root,
)


def _index(name: str) -> scip_pb2.Index:
    index = scip_pb2.Index()
    index.ParseFromString(sample_index_bytes(name))
    return index


def _translated(name: str) -> Tuple[List[Symbol], List[Edge]]:
    return translate_scip_java_to_hg(sample_index_bytes(name), run_id="scip-run")


@pytest.mark.parametrize("name", SAMPLES)
class TestTheRecordingIsWhatItSays:
    def test_producer_documents_and_languages(self, name: str) -> None:
        index = _index(name)
        assert (index.metadata.tool_info.name, index.metadata.tool_info.version) == (
            "scip-java", PRODUCER_VERSION)
        assert index.metadata.project_root == f"file:///{name}"
        assert len(index.documents) == COUNTS[name]["documents"]
        assert {d.language for d in index.documents} <= {"java", "kotlin"}

    def test_every_position_is_in_the_typed_fields(self, name: str) -> None:
        occurrences = [o for d in _index(name).documents for o in d.occurrences]
        assert sum(1 for o in occurrences if len(o.range)) == COUNTS[name]["deprecated_ranges"]
        typed = [o for o in occurrences
                 if {f.field_number for f in unknown_fields.UnknownFieldSet(o)} & {8, 9}]
        assert len(typed) == len(occurrences)

    def test_no_path_of_the_recording_machine_is_in_it(self, name: str) -> None:
        data = sample_index_bytes(name)
        assert b"home/" not in data and b"hg_wt" not in data

    def test_every_indexed_document_is_a_committed_source_file_and_vice_versa(
        self, name: str,
    ) -> None:
        root = sample_root(name)
        on_disk = {p.relative_to(root).as_posix() for p in root.rglob("*")
                   if p.suffix in (".java", ".kt")}
        assert on_disk == {d.relative_path for d in _index(name).documents}


@pytest.mark.parametrize("name", SAMPLES)
class TestTheTranslationAgainstTheSource:
    def test_the_records(self, name: str) -> None:
        symbols, _ = _translated(name)
        assert sorted((s.path, s.span.start_line, s.kind, s.name) for s in symbols) == sorted(
            SYMBOLS[name])

    def test_the_calls_name_the_overload_and_the_constructor(self, name: str) -> None:
        symbols, edges = _translated(name)
        by_id = {s.id: s for s in symbols}
        calls = sorted(
            (by_id[e.src].path, by_id[e.src].name, by_id[e.dst].path, by_id[e.dst].name,
             by_id[e.dst].span.start_line, e.line)
            for e in edges if e.edge_type == "calls" and e.dst in by_id)
        assert calls == sorted(CALLS[name])

    def test_the_calls_that_leave_the_repository(self, name: str) -> None:
        symbols, edges = _translated(name)
        by_id = {s.id: s for s in symbols}
        leaving = [e for e in edges if e.dst not in by_id]
        assert sorted(
            (by_id[e.src].path, by_id[e.src].name, e.line, e.edge_type, e.dst_ref.lang,
             e.dst_ref.module_path, e.dst_ref.name)
            for e in leaving) == sorted(LIBRARY_CALLS[name])
        for edge in leaving:
            assert edge.is_resolved is False and edge.resolved_by is None
            assert edge.dst == (f"{edge.dst_ref.lang}:{edge.dst_ref.module_path}:0-0:"
                                f"{edge.dst_ref.name}:unresolved")
            assert edge.dst_ref.lang == by_id[edge.src].language
            assert edge.meta["scip_dst_symbol"].startswith("scip-java maven ")
            assert edge.origin_run_id == "scip-run"

    def test_what_the_outside_edges_say_of_the_call(self, name: str) -> None:
        """``call_construct`` on a call, never on a construction; the package
        of the declaring type wherever there is one."""
        symbols, edges = _translated(name)
        ids = {s.id for s in symbols}
        stamps = {
            (e.dst_ref.module_path, e.dst_ref.name):
                (e.meta.get("call_construct"), e.meta.get("slot_type_owner"))
            for e in edges if e.dst not in ids}
        assert stamps == {
            "maven_sample": {
                ("java.util.ArrayList", "ArrayList"): (None, "java.util"),
                ("java.util.List", "add"): ("method", "java.util"),
                ("java.io.PrintStream", "println"): ("method", "java.io"),
            },
            "gradle_sample": {
                ("kotlin.collections", "listOf"): ("function", None),
                ("kotlin.collections.Iterable", "sumOf"): ("method", "kotlin.collections"),
            },
        }[name]

    def test_a_reference_not_written_by_the_callee_s_name_is_left_out(self, name: str) -> None:
        index = read_index(sample_index_bytes(name))  # positions as core's reader gives them
        before = sum(len(doc.occurrences) for doc in index.documents)
        root = sample_root(name)
        for path, line, written, _method in NOT_WRITTEN_BY_NAME[name]:
            assert written in (root / path).read_text().splitlines()[line - 1]
        assert drop_outside_calls_not_written_by_name(index) == len(NOT_WRITTEN_BY_NAME[name])
        assert before - sum(len(doc.occurrences) for doc in index.documents) == len(
            NOT_WRITTEN_BY_NAME[name])
        _, edges = _translated(name)
        named = {e.dst_ref.name for e in edges if e.dst_ref is not None}
        assert not named & {method for *_rest, method in NOT_WRITTEN_BY_NAME[name]}

    def test_the_edge_types(self, name: str) -> None:
        _, edges = _translated(name)
        assert dict(Counter(e.edge_type for e in edges)) == EDGE_COUNTS[name]

    def test_every_edge_joins_two_records_of_the_arm(self, name: str) -> None:
        symbols, edges = _translated(name)
        ids = {s.id for s in symbols}
        assert all(e.src in ids for e in edges)
        assert all(e.dst in ids or e.dst_ref is not None for e in edges)
        assert {e.edge_type for e in edges if e.dst not in ids} <= {"calls", "instantiates"}
        assert {s.kind for s in symbols} & {"parameter", "type_parameter", "namespace"} == set()

    def test_the_calls_the_arm_does_not_emit_are_the_ones_listed(self, name: str) -> None:
        """Each line below holds a call in the source; no ``calls`` edge of this
        arm at that line names the callee, nor a constructor of a class of
        that name."""
        symbols, edges = _translated(name)
        by_id = {s.id: s for s in symbols}
        emitted = set()
        for e in edges:
            if e.edge_type == "calls" and e.dst in by_id:
                dst = by_id[e.dst]
                callee = Path(dst.path).stem if dst.name == "<init>" else dst.name
                emitted.add((by_id[e.src].path, e.line, callee))
        root = sample_root(name)
        assert emitted, "reach: the arm emits calls"
        for path, line, callee, _why in CALLS_NOT_EMITTED[name]:
            assert f"{callee}(" in (root / path).read_text().splitlines()[line - 1], (path, line)
            assert (path, line, callee) not in emitted

    def test_every_record_carries_the_declared_origin(self, name: str) -> None:
        ensure_discovered()
        analyzer = get_analyzer("scip_java")
        assert analyzer is not None and analyzer.emits_origin == "scip"
        symbols, edges = _translated(name)
        emitted = {o for r in (*symbols, *edges)
                   for o in ([r.origin] if isinstance(r.origin, str) else r.origin)}
        assert emitted == {analyzer.emits_origin}


def _anchors() -> Dict[str, MergeAnchor]:
    ensure_discovered()
    anchors = {}
    for name in ("java", "kotlin", "scip_java"):
        analyzer = get_analyzer(name)
        assert analyzer is not None and isinstance(analyzer.merge, MergeAnchor)
        anchors[name] = analyzer.merge
    return anchors


@pytest.fixture
def scratch_copy(tmp_path: Path):
    """A copy of a sample outside every ``tests``/``fixtures`` directory name
    file discovery excludes."""
    def copy(name: str) -> Path:
        target = tmp_path / "work" / name
        shutil.copytree(sample_root(name), target)
        return target
    return copy


def _syntax_arms(root: Path) -> Tuple[List[Symbol], List[Edge], Dict[str, str]]:
    symbols: List[Symbol] = []
    edges: List[Edge] = []
    runs: Dict[str, str] = {}
    for language, analyze in (("java", analyze_java), ("kotlin", analyze_kotlin)):
        result = analyze(root)
        assert result.run is not None
        runs[language] = result.run.execution_id
        for symbol in result.symbols:
            if Path(symbol.path).is_absolute():
                symbol.path = Path(symbol.path).relative_to(root).as_posix()
            symbol.origin_run_id = symbol.origin_run_id or result.run.execution_id
        symbols.extend(result.symbols)
        edges.extend(result.edges)
    return symbols, edges, runs


@pytest.mark.parametrize("name", SAMPLES)
class TestTheDeclaredAnchorsPairTheRecording:
    def test_pairing_under_the_declared_rule(self, name: str, scratch_copy) -> None:
        anchors = _anchors()
        scip_symbols, _ = _translated(name)
        syntax, _, _ = _syntax_arms(scratch_copy(name))
        assert syntax, "reach: the syntax arms saw the sample"
        by_key: Dict[Tuple[str, str], List[Symbol]] = {}
        for symbol in syntax:
            key = anchors[symbol.language].name_key(symbol.name)
            by_key.setdefault((symbol.path, key), []).append(symbol)
        paired: List[Tuple[Symbol, Symbol]] = []
        ambiguous = 0
        alone: List[Tuple[str, str, int]] = []
        for symbol in scip_symbols:
            twins = [t for t in by_key.get((symbol.path, anchors["scip_java"].name_key(symbol.name)), [])
                     if t.span.start_line <= symbol.span.start_line <= t.span.end_line]
            if len(twins) == 1:
                paired.append((symbol, twins[0]))
            elif twins:
                ambiguous += 1
            else:
                alone.append((symbol.kind, symbol.name, symbol.span.start_line))
        claimed = {id(twin) for _, twin in paired}
        assert len(claimed) == len(paired), "no syntax-arm record is claimed twice"
        assert {"scip_symbols": len(scip_symbols), "paired": len(paired), "ambiguous": ambiguous,
                "syntax_only": len(syntax) - len(paired)} == PAIRING[name]
        assert sorted(alone) == sorted(k[:3] for k in INDEX_ONLY[name])
        assert sorted((s.kind, t.kind) for s, t in paired if s.kind != t.kind) == sorted(
            PAIRS_THAT_DISAGREE[name])

    def test_the_merge_pass_folds_every_pair_and_loses_no_record(
        self, name: str, scratch_copy,
    ) -> None:
        syntax, syntax_edges, runs = _syntax_arms(scratch_copy(name))
        scip_symbols, scip_edges = _translated(name)
        analysis_runs = [{"execution_id": runs["java"], "pass": "java"},
                         {"execution_id": runs["kotlin"], "pass": "kotlin"},
                         {"execution_id": "scip-run", "pass": "scip_java"}]
        symbols = [*syntax, *scip_symbols]
        edges = [*syntax_edges, *scip_edges]
        report = merge_producer_records(symbols, edges, analysis_runs)
        assert len(report.merged) == PAIRING[name]["paired"]
        assert report.ambiguous == []
        assert len(symbols) == len(syntax) + len(scip_symbols) - PAIRING[name]["paired"]
        ids = {s.id for s in symbols}
        assert all(e.src in ids for e in scip_edges)
        assert all(e.dst in ids or e.dst_ref is not None for e in scip_edges)

    def test_how_the_library_calls_meet_the_syntax_arms(self, name: str, scratch_copy) -> None:
        syntax, syntax_edges, runs = _syntax_arms(scratch_copy(name))
        scip_symbols, scip_edges = _translated(name)
        names = {callee for *_rest, callee in LIBRARY_CALLS[name]}
        symbols = [*syntax, *scip_symbols]
        edges = [*syntax_edges, *scip_edges]
        merge_producer_records(symbols, edges, [
            {"execution_id": runs["java"], "pass": "java"},
            {"execution_id": runs["kotlin"], "pass": "kotlin"},
            {"execution_id": "scip-run", "pass": "scip_java"}])
        ids = {s.id for s in symbols}
        lines = {line for _p, _s, line, *_rest in LIBRARY_CALLS[name]}

        def callee(edge: Edge) -> str:
            return edge.dst_ref.name if edge.dst_ref else (edge.meta or {}).get("callee_name", "")

        met = sorted(
            (e.line, e.edge_type, e.dst, tuple(sorted(e.origin)))
            for e in edges
            if e.dst not in ids and e.line in lines and callee(e) in names
            and e.edge_type in ("calls", "instantiates"))
        assert met == sorted(MERGED_LIBRARY_CALLS[name])
