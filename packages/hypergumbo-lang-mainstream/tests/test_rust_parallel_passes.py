# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Rust analyzer gives the same output with its passes run in forked
workers as in one process: each worker's Pass-1 tables merge in file order,
and each file's Pass-2 effects (its import table, the ``runs_with_type``
marks on its methods) come back to the run's symbols."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.ir import AnalysisRun
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.rust import RustAnalyzer

FILES = {
    "src/lib.rs": "pub mod shapes;\npub mod util;\nuse crate::shapes::Square;\n"
                  "pub fn area(s: &Square) -> u32 { util::double(s.side) }\n",
    "src/shapes.rs": (
        "use std::fmt;\npub struct Square { pub side: u32 }\n"
        "impl fmt::Display for Square {\n"
        "    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result { write!(f, \"{}\", self.side) }\n}\n"
        "impl Drop for Square { fn drop(&mut self) {} }\n"
    ),
    "src/util.rs": "pub fn double(v: u32) -> u32 { v * 2 }\n",
    "src/main.rs": "use mylib::area;\nfn main() { let s = mylib::shapes::Square { side: 2 }; area(&s); }\n",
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
    serial = output_of(RustAnalyzer().analyze(tmp_path))
    assert any('"runs_with_type": "destructor"' in s for s in serial["symbols"])
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(RustAnalyzer().analyze(tmp_path)) == serial
    assert forked_workers.stats["workers"] >= 8 and forked_workers.stats["failed"] == 0


def test_pass1_state_merges_and_a_file_read_alone_gets_its_own_tables(tmp_path: Path) -> None:
    analyzer = RustAnalyzer()
    state = analyzer.fresh_pass1_state()
    state.seen_files["a.rs"] = tmp_path / "a.rs"
    state.method_owner["m"] = ("T", "trait")
    analyzer.merge_pass1_state(state._replace(seen_files={"b.rs": tmp_path / "b.rs"}))
    assert list(analyzer._seen_files[1]) == ["a.rs", "b.rs"]
    import tree_sitter
    import tree_sitter_rust

    source = b"fn f() {}\n"
    tree = tree_sitter.Parser(tree_sitter.Language(tree_sitter_rust.language())).parse(source)
    lone = RustAnalyzer()
    run = AnalysisRun.create(pass_id="rust", version="0")
    lone.extract_symbols_from_file(tree, source, tmp_path / "c.rs", "c.rs", run)
    assert lone._seen_files == (run.execution_id, {"c.rs": tmp_path / "c.rs"})
    other = AnalysisRun.create(pass_id="rust", version="0")
    lone.extract_symbols_from_file(tree, source, tmp_path / "d.rs", "d.rs", other)
    assert lone._seen_files == (other.execution_id, {"d.rs": tmp_path / "d.rs"})
