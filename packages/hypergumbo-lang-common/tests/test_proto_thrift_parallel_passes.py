# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Proto and Thrift analyzers share their files among forked workers and
give the serial output: symbols, edges, the failed-file record of a file
whose reading raised, and the counts of files read and skipped."""
from __future__ import annotations

from pathlib import Path
from types import ModuleType

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_common.proto as proto
import hypergumbo_lang_common.thrift as thrift
from hypergumbo_core.parallel_parity import output_of

FIXTURES: dict[str, tuple[ModuleType, type, dict[str, str]]] = {
    "proto": (proto, proto.ProtoAnalyzer, {
        "api/a.proto": 'syntax = "proto3";\nimport "api/b.proto";\nmessage A { B b = 1; }\n',
        "api/b.proto": 'syntax = "proto3";\nmessage B {}\n',
        "api/bad.proto": 'syntax = "proto3";\nmessage Bad {}\n',
        "svc/s.proto": 'syntax = "proto3";\nimport "api/a.proto";\n'
                       "service S { rpc Get(A) returns (A); }\n",
    }),
    "thrift": (thrift, thrift.ThriftAnalyzer, {
        "idl/a.thrift": 'include "b.thrift"\nstruct A { 1: b.B b }\n',
        "idl/b.thrift": "struct B {}\n",
        "idl/bad.thrift": "struct Bad {}\n",
        "idl/s.thrift": 'include "a.thrift"\nservice S { a.A get(1: a.A x) }\n',
    }),
}


@pytest.mark.parametrize("lang", list(FIXTURES))
def test_forked_files_give_the_serial_output(
    lang: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, cls, files = FIXTURES[lang]
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    real = module._extract_symbols_and_edges

    def broken(tree, source, rel_path, *rest):
        if Path(rel_path).stem == "bad":
            raise RuntimeError("broken file")
        return real(tree, source, rel_path, *rest)

    monkeypatch.setattr(module, "_extract_symbols_and_edges", broken)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = cls().analyze(tmp_path)
    serial = output_of(result)
    assert [Path(f["path"]).stem for f in result.run.failed_files] == ["bad"]
    assert (result.run.files_analyzed, result.run.files_skipped) == (3, 1)
    assert serial["symbols"] and serial["edges"]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = cls().analyze(tmp_path)
        assert output_of(forked) == serial
        assert (forked.run.files_analyzed, forked.run.files_skipped) == (3, 1)
