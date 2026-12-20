# SPDX-License-Identifier: AGPL-3.0-or-later
"""The MATLAB analyzer's own loop shares both passes among forked workers
and gives the serial output; a file whose walk raises part-way keeps, in
either pass, what it made before the error, wherever it was read."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_common.matlab as matlab
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.matlab import MatlabAnalyzer

FILES = {
    "toolbox/area.m": "function a = area(r)\n  a = pi * square(r);\nend\n",
    "toolbox/square.m": "function y = square(x)\n  y = x .* x;\nend\n",
    "toolbox/Shape.m": "classdef Shape\n  methods\n    function s = scale(obj, k)\n"
                       "      s = area(k);\n    end\n  end\nend\n",
    "toolbox/broken.m": "function b = broken(x)\n  b = area(x);\nend\nfunction c = later(x)\n  c = square(x);\nend\n",
    "scripts/run_all.m": "function run_all()\n  disp(area(2));\n  disp(square(3));\nend\n",
}


def _repo(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def _raising_after_first(real, marker: str, seen: dict[int, int]):
    """``real``, which raises in ``broken.m`` once one call has been made
    there: the file keeps what that first call made."""
    def walk(node, *args, **kw):
        path = args[0] if marker == "symbols" else args[3]
        if str(path).endswith("broken.m") and node.type == "function_definition":
            seen[id(walk)] = seen.get(id(walk), 0) + 1
            if seen[id(walk)] > 1:
                raise RuntimeError(f"broken {marker}")
        return real(node, *args, **kw)
    return walk


def test_forked_passes_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(tmp_path)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)

    def analyze(workers: str):
        seen: dict[int, int] = {}
        monkeypatch.setattr(matlab, "_extract_symbols_recursive", _raising_after_first(
            real_symbols, "symbols", seen))
        monkeypatch.setattr(matlab, "_extract_edges_recursive", _raising_after_first(
            real_edges, "edges", seen))
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        return MatlabAnalyzer().analyze(repo)

    real_symbols, real_edges = matlab._extract_symbols_recursive, matlab._extract_edges_recursive
    result = analyze("1")
    serial = output_of(result)
    assert serial["edges"]
    assert {f["path"] for f in result.run.failed_files} == {"toolbox/broken.m"}
    assert any(s.name == "broken" for s in result.symbols)
    assert not any(s.name == "later" for s in result.symbols)
    for workers in ("2", "3"):
        assert output_of(analyze(workers)) == serial
