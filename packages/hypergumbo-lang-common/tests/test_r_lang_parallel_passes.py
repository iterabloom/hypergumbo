# SPDX-License-Identifier: AGPL-3.0-or-later
"""The R analyzer's own loop shares both passes among forked workers and
gives the serial output: symbols, edges, usage contexts, tables, warnings
and failed files. A file whose walk raises part-way keeps what it made;
a file Pass 1 read crosses from a worker without its tree."""
from __future__ import annotations

import pickle
from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_common.r_lang as r_lang
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.r_lang import RAnalyzer, _RFile

FILES = {
    "pkg/DESCRIPTION": "Package: shapes\nVersion: 0.1\n",
    "pkg/NAMESPACE": "export(area)\n",
    "pkg/R/area.R": "area <- function(r) pi * square(r)\n",
    "pkg/R/square.R": "square <- function(x) x * x\n",
    "pkg/tests/testthat/helper-data.R": "radius <- function() 2\n",
    "pkg/tests/testthat/test-area.R": "test_that('area', { expect_equal(area(radius()), 4 * pi) })\n",
    "scripts/report.R": "library(shapes)\nsource('util.R')\nmain <- function() fmt(area(2))\n",
    "scripts/util.R": "fmt <- function(v) format(v)\n",
    "scripts/broken.R": "library(stats)\nfirst <- function() 1\nsecond <- function() first()\n",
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
    real = r_lang._extract_r_symbols

    def symbols(root, source, rel_path, *rest, **kw):
        real(root, source, rel_path, *rest, **kw)
        if rel_path.endswith("broken.R"):
            raise RuntimeError("broken symbols")

    monkeypatch.setattr(r_lang, "_extract_r_symbols", symbols)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = RAnalyzer().analyze(repo)
    serial = output_of(result)
    assert serial["edges"] and serial["usage_contexts"] and serial["import_scopes"]
    assert [f["path"] for f in result.run.failed_files] == ["scripts/broken.R"]
    assert len(result.run.warnings) == 1
    # The walk's symbols and imports edge before the error are kept.
    assert any(s.name == "second" for s in result.symbols)
    assert (result.run.files_analyzed, result.run.files_skipped) == (7, 1)
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = RAnalyzer().analyze(repo)
        assert output_of(forked) == serial
        assert (forked.run.files_analyzed, forked.run.files_skipped) == (7, 1)


def test_a_file_record_crosses_without_its_tree() -> None:
    record = _RFile("a.R", b"f <- function() 1", ["stats"], [], tree=object())
    copy = pickle.loads(pickle.dumps(record))  # noqa: S301 - our own bytes
    assert copy.tree is None and copy.source == b"f <- function() 1"
    assert copy.attached == ["stats"] and record.tree is not None
