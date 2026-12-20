# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PureScript analyzer's own loop shares both passes among forked
workers and gives the serial output, failed files included: a file whose
symbols raise adds none, yet the owners of the equations it read still
anchor its calls, wherever the file was read."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.purescript import PureScriptAnalyzer, _PureScriptExtractor

FILES = {
    "src/Data/Shape.purs": "module Data.Shape where\n\narea :: Int -> Int\narea r = square r\n\n"
                           "square :: Int -> Int\nsquare x = x * x\n",
    "src/Main.purs": "module Main where\n\nimport Data.Shape\n\nmain = area 2\n",
    "src/Broken.purs": "module Broken where\n\nhelper x = area x\n",
    "src/NoEdges.purs": "module NoEdges where\n\nrun y = square y\n",
}


def _repo(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def test_forked_passes_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(tmp_path)
    real_add, real_edges = _PureScriptExtractor._add_function, _PureScriptExtractor._extract_edges

    def add_function(self, node, name, equations, path):
        real_add(self, node, name, equations, path)
        if path.name == "Broken.purs":
            raise RuntimeError("broken symbols")

    def extract_edges(self, node, path):
        if path.name == "NoEdges.purs" and node.type == "exp_apply":
            raise RuntimeError("broken edges")
        real_edges(self, node, path)

    monkeypatch.setattr(_PureScriptExtractor, "_add_function", add_function)
    monkeypatch.setattr(_PureScriptExtractor, "_extract_edges", extract_edges)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = PureScriptAnalyzer().analyze(repo)
    serial = output_of(result)
    assert [f["path"] for f in result.run.failed_files] == ["src/Broken.purs", "src/NoEdges.purs"]
    assert result.run.files_skipped == 1
    assert not any(s.path == "src/Broken.purs" for s in result.symbols)
    # The call in Broken.purs is anchored on the owner its equation recorded.
    assert any(e.src.startswith("purescript:src/Broken.purs") for e in result.edges)
    assert not any(e.src.startswith("purescript:src/NoEdges.purs") for e in result.edges)
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = PureScriptAnalyzer().analyze(repo)
        assert output_of(forked) == serial
        assert forked.run.files_skipped == 1
