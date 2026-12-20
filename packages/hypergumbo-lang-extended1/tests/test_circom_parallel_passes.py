# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Circom analyzer gives the same output with its passes run in forked
workers as in one process: each worker's Pass-1 record merges in file
order, and the scope is built from the whole record before Pass 2. The
forked runs here are in this process, so the merge is measured."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.ir import AnalysisRun
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_extended1.circom import CircomTreeSitterAnalyzer, _Pass1Record

pytest.importorskip("tree_sitter_circom")

FILES = {
    "circuits/bits.circom": "pragma circom 2.0.0;\n"
                            "template Num2Bits(n) {\n    signal input in;\n"
                            "    signal output out[n];\n    out[0] <-- in;\n}\n",
    "circuits/main.circom": "pragma circom 2.0.0;\ninclude \"bits.circom\";\n"
                            "template Main() {\n    signal input x;\n"
                            "    component b = Num2Bits(8);\n    b.in <== x;\n}\n"
                            "component main = Main();\n",
    "circuits/other.circom": "pragma circom 2.0.0;\ninclude \"./bits.circom\";\n"
                             "template Other() {\n    signal input y;\n"
                             "    component b = Num2Bits(4);\n    b.in <== y;\n}\n",
}


def test_forked_passes_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(CircomTreeSitterAnalyzer().analyze(tmp_path))
    assert serial["edges"]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(CircomTreeSitterAnalyzer().analyze(tmp_path)) == serial
    assert forked_workers.stats["workers"] >= 4 and forked_workers.stats["failed"] == 0


def test_a_worker_starts_from_an_empty_record_on_self() -> None:
    analyzer = CircomTreeSitterAnalyzer()
    record = analyzer.fresh_pass1_state()
    assert record is analyzer._record and record == _Pass1Record()


def test_pass_2_on_its_own_builds_the_scope_itself(tmp_path: Path) -> None:
    """Outside ``analyze`` (no ``pass2_facts``), the first file's Pass 2
    builds the scope from the record."""
    import tree_sitter
    import tree_sitter_circom

    source = FILES["circuits/bits.circom"].encode()
    tree = tree_sitter.Parser(tree_sitter.Language(tree_sitter_circom.language())).parse(source)
    analyzer = CircomTreeSitterAnalyzer()
    run = AnalysisRun.create(pass_id="circom", version="0")
    analysis = analyzer.extract_symbols_from_file(tree, source, tmp_path / "bits.circom", "bits.circom", run)
    assert analyzer._scope is None
    analyzer.extract_edges_from_file(
        tree, source, tmp_path / "bits.circom", "bits.circom",
        analysis.symbol_by_name, {}, run, {}, None,  # type: ignore[arg-type]
    )
    assert analyzer._scope is not None
