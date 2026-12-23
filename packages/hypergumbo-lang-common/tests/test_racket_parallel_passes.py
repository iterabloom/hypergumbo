# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Racket analyzer's own loop shares both passes among forked workers
and gives the serial output; a file whose walk raises part-way keeps, in
either pass, what it made before the error, wherever it was read."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.racket import RacketAnalyzer, _RacketExtractor

FILES = {
    "shapes/area.rkt": "#lang racket\n(define (square x) (* x x))\n(define (area r) (* 3 (square r)))\n",
    "shapes/main.rkt": "#lang racket\n(define (main) (area 2))\n(struct point (x y))\n",
    "shapes/broken.rkt": "#lang racket\n(define (first) (square 1))\n(define (second) (area 1))\n",
    "shapes/util.rkt": "#lang racket\n(define limit 10)\n(define (clamp v) (min v limit))\n",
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
    real_symbols, real_edges = _RacketExtractor._extract_symbols, _RacketExtractor._extract_edges

    def extract_symbols(self, node, path):
        if path.name == "broken.rkt" and node.start_point[0] == 2 and node.type == "list":
            raise RuntimeError("broken symbols")
        real_symbols(self, node, path)

    def extract_edges(self, node, path):
        if path.name == "broken.rkt" and node.start_point[0] == 2 and node.type == "list":
            raise RuntimeError("broken edges")
        real_edges(self, node, path)

    monkeypatch.setattr(_RacketExtractor, "_extract_symbols", extract_symbols)
    monkeypatch.setattr(_RacketExtractor, "_extract_edges", extract_edges)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = RacketAnalyzer().analyze(repo)
    serial = output_of(result)
    assert [f["path"] for f in result.run.failed_files] == ["shapes/broken.rkt"] * 2
    # What the broken file made before the error is kept, in both passes.
    assert any(s.name == "first" for s in result.symbols)
    assert not any(s.name == "second" for s in result.symbols)
    assert any(e.src.startswith("racket:shapes/broken.rkt") for e in result.edges)
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(RacketAnalyzer().analyze(repo)) == serial
