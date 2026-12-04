# SPDX-License-Identifier: AGPL-3.0-or-later
"""ADR-0057 §12: the two TypeScript arms on the recorded scip-typescript 0.4.0 output.

The syntax arm is the live ``javascript`` analyzer; the SCIP arm is the
committed recording of the real producer through this package's
translation. Nothing here derives the SCIP arm from the syntax arm's
records. What is pinned: the recording is what its module says; the
translation emits the records and the ``calls`` edges the recording module
lists, which were written from the SOURCE of the sample; the declared
anchors pair every one of this arm's records with one record of the syntax
arm; and the merge pass makes one node of each pair and loses none.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import List, Tuple

from hypergumbo_core.analyze.base import populate_kind_stable_ids
from hypergumbo_core.analyze.merge_producers import merge_producer_records
from hypergumbo_core.analyze.registry import MergeAnchor, ensure_discovered, get_analyzer
from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.descriptor import is_local_symbol
from hypergumbo_lang_mainstream.js_ts import analyze_javascript
from hypergumbo_lang_scip_typescript.translate import translate_scip_typescript_to_hg

from recorded_scip_typescript_0_4_0 import (
    PRODUCER_VERSION,
    SAMPLE_PROJECT_CALLS,
    SAMPLE_PROJECT_CALLS_NOT_EMITTED,
    SAMPLE_PROJECT_COUNTS,
    SAMPLE_PROJECT_EDGE_TYPES,
    SAMPLE_PROJECT_KIND_DIFFERENCES,
    SAMPLE_PROJECT_PAIRING,
    SAMPLE_PROJECT_PATHS,
    SAMPLE_PROJECT_SYMBOLS,
    sample_project_index_bytes,
    sample_project_root,
)


def _index() -> scip_pb2.Index:
    index = scip_pb2.Index()
    index.ParseFromString(sample_project_index_bytes())
    return index


def _translated() -> Tuple[List[Symbol], List[Edge]]:
    return translate_scip_typescript_to_hg(sample_project_index_bytes(), run_id="scip-run")


class TestTheRecordingIsWhatItSays:
    def test_producer_documents_and_silences(self) -> None:
        index = _index()
        assert (index.metadata.tool_info.name, index.metadata.tool_info.version) == (
            "scip-typescript", PRODUCER_VERSION)
        assert index.metadata.project_root == "file:///sample_project"
        assert len(index.documents) == SAMPLE_PROJECT_COUNTS["documents"]
        assert all(d.language == "" for d in index.documents)
        infos = [si for d in index.documents for si in d.symbols if not is_local_symbol(si.symbol)]
        assert len(infos) == SAMPLE_PROJECT_COUNTS["global_symbols"]
        assert all(si.kind == 0 for si in infos)
        assert all(si.documentation and si.documentation[0].startswith("```ts\n") for si in infos)

    def test_no_path_of_the_recording_machine_is_in_it(self) -> None:
        """With no ``package.json`` above a file the indexer names its symbols
        by the file's absolute path, without the leading slash."""
        data = sample_project_index_bytes()
        assert b"home/" not in data and b"sample_project/src" not in data
        assert (sample_project_root() / "package.json").is_file()
        assert b"scip-typescript npm sample 1.0.0 src/`shapes.ts`/Square#" in data

    def test_one_file_is_in_two_projects(self) -> None:
        paths = Counter(d.relative_path for d in _index().documents)
        assert len(paths) == SAMPLE_PROJECT_COUNTS["paths"]
        assert paths["src/shapes.ts"] == 2 and max(paths.values()) == 2

    def test_every_indexed_document_is_a_committed_source_file_and_vice_versa(self) -> None:
        root = sample_project_root()
        on_disk = {p.relative_to(root).as_posix() for p in root.rglob("*")
                   if p.suffix in (".ts", ".js")}
        assert on_disk == {d.relative_path for d in _index().documents} == set(SAMPLE_PROJECT_PATHS)

    def test_the_overloaded_function_has_three_definitions_under_one_string(self) -> None:
        (shapes, _copy) = [d for d in _index().documents if d.relative_path == "src/shapes.ts"]
        definitions = [o.range[0] + 1 for o in shapes.occurrences
                       if o.symbol_roles & 1 and o.symbol.endswith("/scale().")]
        assert definitions == [36, 37, 38]

    def test_accessors_and_constructors_are_named_in_angle_brackets(self) -> None:
        names = {si.symbol.rsplit("/", 1)[-1] for d in _index().documents for si in d.symbols}
        assert {"Square#`<get>size`().", "Square#`<set>size`().", "Square#`<constructor>`()."} <= names


class TestTheTranslationAgainstTheSource:
    def test_the_records(self) -> None:
        symbols, _ = _translated()
        assert sorted((s.path, s.span.start_line, s.kind, s.name) for s in symbols) == sorted(
            SAMPLE_PROJECT_SYMBOLS)

    def test_each_record_is_one_token_with_the_producers_string(self) -> None:
        symbols, _ = _translated()
        assert all("scip_symbol" in (s.meta or {}) for s in symbols)
        assert all(s.span.start_line == s.span.end_line for s in symbols)
        assert {s.language for s in symbols} == {"typescript", "javascript"}

    def test_the_calls(self) -> None:
        symbols, edges = _translated()
        by_id = {s.id: s for s in symbols}
        calls = sorted(
            (by_id[e.src].path, by_id[e.src].name, by_id[e.dst].path, by_id[e.dst].name, e.line)
            for e in edges if e.edge_type == "calls")
        assert calls == sorted(SAMPLE_PROJECT_CALLS)

    def test_the_edge_types(self) -> None:
        _, edges = _translated()
        assert dict(Counter(e.edge_type for e in edges)) == SAMPLE_PROJECT_EDGE_TYPES

    def test_every_edge_joins_two_records_of_the_arm(self) -> None:
        symbols, edges = _translated()
        ids = {s.id for s in symbols}
        assert all(e.src in ids and e.dst in ids for e in edges)
        assert {s.kind for s in symbols} & {"namespace", "parameter", "declaration"} == set()

    def test_the_calls_the_arm_does_not_emit_are_the_ones_listed(self) -> None:
        """Each line below holds a call in the source; none is a ``calls`` edge
        of this arm at that line with that callee."""
        symbols, edges = _translated()
        by_id = {s.id: s for s in symbols}
        emitted = {(by_id[e.src].path, e.line, by_id[e.dst].name)
                   for e in edges if e.edge_type == "calls"}
        root = sample_project_root()
        for path, line, callee, _why in SAMPLE_PROJECT_CALLS_NOT_EMITTED:
            assert f"{callee}(" in (root / path).read_text().splitlines()[line - 1], (path, line)
            assert (path, line, callee) not in emitted

    def test_every_record_carries_the_declared_origin(self) -> None:
        """The declaration is checked against the emission: ADR-0057 §14 joins
        ``Edge.origin`` back to the registry through ``emits_origin``."""
        ensure_discovered()
        analyzer = get_analyzer("scip_typescript")
        assert analyzer is not None and analyzer.emits_origin == "scip"
        symbols, edges = _translated()
        assert symbols and edges
        emitted = {o for r in (*symbols, *edges)
                   for o in ([r.origin] if isinstance(r.origin, str) else r.origin)}
        assert emitted == {analyzer.emits_origin}


def _anchors() -> Tuple[MergeAnchor, MergeAnchor]:
    ensure_discovered()
    incumbent, scip = get_analyzer("javascript"), get_analyzer("scip_typescript")
    assert incumbent is not None and scip is not None
    assert isinstance(incumbent.merge, MergeAnchor) and isinstance(scip.merge, MergeAnchor)
    return incumbent.merge, scip.merge


def _syntax_arm() -> Tuple[List[Symbol], List[Edge], str]:
    root = sample_project_root()
    result = analyze_javascript(root)
    assert result.run is not None
    for symbol in result.symbols:
        if Path(symbol.path).is_absolute():
            symbol.path = Path(symbol.path).relative_to(root).as_posix()
        symbol.origin_run_id = symbol.origin_run_id or result.run.execution_id
    return list(result.symbols), list(result.edges), result.run.execution_id


class TestTheDeclaredAnchorsPairTheRecording:
    def test_pairing_under_the_declared_rule(self) -> None:
        incumbent, scip_anchor = _anchors()
        scip_symbols, _ = _translated()
        syntax, _, _ = _syntax_arm()
        by_key: dict[tuple[str, str], list[Symbol]] = {}
        for symbol in syntax:
            by_key.setdefault((symbol.path, incumbent.name_key(symbol.name)), []).append(symbol)
        paired: list[tuple[Symbol, Symbol]] = []
        ambiguous = 0
        for symbol in scip_symbols:
            twins = [t for t in by_key.get((symbol.path, scip_anchor.name_key(symbol.name)), [])
                     if t.span.start_line <= symbol.span.start_line <= t.span.end_line]
            if len(twins) == 1:
                paired.append((symbol, twins[0]))
            elif twins:
                ambiguous += 1
        claimed = {id(twin) for _, twin in paired}
        assert len(claimed) == len(paired), "no syntax-arm record is claimed twice"
        assert {"scip_symbols": len(scip_symbols), "paired": len(paired), "ambiguous": ambiguous,
                "syntax_only": len(syntax) - len(paired)} == SAMPLE_PROJECT_PAIRING
        assert sorted((s.kind, t.kind) for s, t in paired if s.kind != t.kind) == (
            SAMPLE_PROJECT_KIND_DIFFERENCES)

    def test_the_getter_pairs_the_getter_and_the_setter_the_setter(self) -> None:
        incumbent, _ = _anchors()
        scip_symbols, _ = _translated()
        syntax, _, _ = _syntax_arm()
        for kind in ("getter", "setter"):
            (ours,) = [s for s in scip_symbols if s.kind == kind]
            (theirs,) = [t for t in syntax if t.kind == kind and incumbent.name_key(t.name) == "size"]
            assert theirs.span.start_line <= ours.span.start_line <= theirs.span.end_line


class TestTheMergePassOnBothArms:
    def _merged(self) -> Tuple[List[Symbol], List[Edge], int]:
        syntax, syntax_edges, run_id = _syntax_arm()
        scip_symbols, scip_edges = _translated()
        symbols = syntax + scip_symbols
        # What ``run_all_analyzers`` does to every producer's symbols before
        # the merge pass sees them.
        populate_kind_stable_ids(symbols)
        edges = syntax_edges + scip_edges
        runs = [{"execution_id": run_id, "pass": "javascript"},
                {"execution_id": "scip-run", "pass": "scip_typescript"}]
        report = merge_producer_records(symbols, edges, runs)
        assert report.ambiguous == []
        return symbols, edges, len(report.merged)

    def test_one_node_per_pair_and_none_lost(self) -> None:
        symbols, _, merged = self._merged()
        assert merged == SAMPLE_PROJECT_PAIRING["paired"]
        assert len(symbols) == SAMPLE_PROJECT_PAIRING["paired"] + SAMPLE_PROJECT_PAIRING["syntax_only"]
        both = [s for s in symbols if not isinstance(s.origin, str) and len(s.origin) == 2]
        assert len(both) == SAMPLE_PROJECT_PAIRING["paired"]

    def test_the_merged_record_keeps_the_syntax_arms_kind_and_item(self) -> None:
        symbols, _, _ = self._merged()
        (constructor,) = [s for s in symbols if s.name == "Square.constructor"]
        assert constructor.kind == "method"
        assert (constructor.span.start_line, constructor.span.end_line) == (17, 19)
        (label,) = [s for s in symbols if s.name == "label"]
        assert (label.kind, label.span.start_line, label.span.end_line) == ("function", 43, 45)

    def test_the_arms_edges_end_at_merged_nodes(self) -> None:
        symbols, edges, _ = self._merged()
        ids = {s.id for s in symbols}
        scip_edges = [e for e in edges if "scip" in ([e.origin] if isinstance(e.origin, str) else e.origin)]
        assert scip_edges and all(e.src in ids and e.dst in ids for e in scip_edges)
        by_id = {s.id: s for s in symbols}
        assert ("Square.area", "scale") in {
            (by_id[e.src].name, by_id[e.dst].name) for e in scip_edges if e.edge_type == "calls"}
