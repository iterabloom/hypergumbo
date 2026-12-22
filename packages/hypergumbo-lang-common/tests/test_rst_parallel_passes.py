# SPDX-License-Identifier: AGPL-3.0-or-later
"""The RST analyzer shares its files among forked workers and gives the
serial output: a ``:ref:`` resolves against every file's targets once all are
read, and a file whose reading raises adds nothing, its targets included."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_common.rst as rst
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.rst import RSTAnalyzer

FILES = {
    "docs/a.rst": ".. _intro:\n\nIntro\n=====\n\nSee :ref:`usage` and :ref:`gone`.\n",
    "docs/bad.rst": ".. _gone:\n\nGone\n====\n\nText.\n",
    "docs/b.rst": ".. _usage:\n\nUsage\n=====\n\nBack to :ref:`intro`.\n\n"
                  ".. toctree::\n\n   a\n",
    "docs/c.rst": "Other\n-----\n\n.. _usage:\n\nSee :ref:`usage`.\n",
}


def test_forked_files_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    real = rst._RSTExtractor._extract_section

    def broken(self, node, path):
        if path.name == "bad.rst":
            raise RuntimeError("broken section")
        return real(self, node, path)

    monkeypatch.setattr(rst._RSTExtractor, "_extract_section", broken)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = RSTAnalyzer().analyze(tmp_path)
    serial = output_of(result)
    assert [f["path"] for f in result.run.failed_files] == ["docs/bad.rst"]
    assert (result.run.files_analyzed, result.run.files_skipped) == (3, 1)
    assert not any(s.path == "docs/bad.rst" for s in result.symbols)
    refs = [e for e in result.edges if e.edge_type == "references"]
    assert sorted(e.is_resolved for e in refs) == [False, False, False, True]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = RSTAnalyzer().analyze(tmp_path)
        assert output_of(forked) == serial
        assert (forked.run.files_analyzed, forked.run.files_skipped) == (3, 1)
