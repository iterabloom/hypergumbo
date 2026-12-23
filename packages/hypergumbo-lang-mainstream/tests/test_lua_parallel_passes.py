# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Lua analyzer shares both passes among forked workers and gives the
serial output: a worker's Pass-1 file comes back without its tree and is
parsed again, Pass 2 of a file reads the other files' trees (a ``require``
reads the module's ``return``), and a file that raises in either pass is
recorded and counted where a serial run records it."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_mainstream.lua as lua
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.lua import LuaAnalyzer

FILES = {
    "shapes.lua": "local M = {}\nfunction M.area(s) return s.side * s.side end\n"
                  "function M:grow() self.side = self.side + 1 end\nreturn M\n",
    "util.lua": "local function double(v) return v * 2 end\nreturn { double = double }\n",
    "main.lua": "local shapes = require('shapes')\nlocal util = require('util')\n"
                "local function run(s) return util.double(shapes.area(s)) end\nrun({side = 2})\n",
    "broken_symbols.lua": "local function f() end\nf()\n",
    "broken_edges.lua": "local function g() end\ng()\n",
}


def test_forked_passes_give_the_serial_output_and_record_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        (tmp_path / rel).write_text(text)
    real_bindings, real_edges = lua._binding_symbols, lua._extract_edges_from_file

    def bindings(tree, source, rel_path, run_id):  # type: ignore[no-untyped-def]
        if rel_path == "broken_symbols.lua":
            raise RuntimeError("broken symbols")
        return real_bindings(tree, source, rel_path, run_id)

    def edges(fa, calls, run_id):  # type: ignore[no-untyped-def]
        if fa.path == "broken_edges.lua":
            raise RuntimeError("broken edges")
        return real_edges(fa, calls, run_id)

    monkeypatch.setattr(lua, "_binding_symbols", bindings)
    monkeypatch.setattr(lua, "_extract_edges_from_file", edges)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = LuaAnalyzer().analyze(tmp_path)
    serial = output_of(result)
    assert sorted(f["path"] for f in result.run.failed_files) == [
        "broken_edges.lua", "broken_symbols.lua",
    ]
    assert (result.run.files_analyzed, result.run.files_skipped) == (4, 1)
    # A call through a ``require`` binds to the module file's function.
    assert any("require_alias_call" in e for e in serial["edges"])
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = LuaAnalyzer().analyze(tmp_path)
        assert output_of(forked) == serial
        assert (forked.run.files_analyzed, forked.run.files_skipped) == (4, 1)
    assert forked_workers.stats["workers"] >= 8 and forked_workers.stats["failed"] == 0


def test_a_file_from_a_worker_is_sent_without_its_tree() -> None:
    found = lua._LuaFileSymbols("a.lua", b"", [], [], tree=object())
    assert found.__getstate__()["tree"] is None
