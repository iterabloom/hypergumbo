# SPDX-License-Identifier: AGPL-3.0-or-later
"""BitBake gives the same output with Pass 1 in forked workers as in one
process. Pass 1 keeps each file's inherit and require references in the
module-level ``_pending_ref_store``, keyed by file: a worker starts it empty
and what it found joins the run's. The forked runs here are in this
process, so the merge is measured; a worker's fresh state is checked
directly."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_extended1 import bitbake
from hypergumbo_lang_extended1.bitbake import BitBakeAnalyzer

FILES = {
    "classes/base.bbclass": 'do_build() {\n    echo build\n}\naddtask build\n',
    "classes/demo.bbclass": 'inherit base\nDEMO_FLAGS = "-O2"\n',
    "recipes/common.inc": 'LICENSE = "MIT"\n',
    "recipes/app_1.0.bb": 'inherit demo\nrequire common.inc\nSRC_URI = "file://a.c"\n',
    "recipes/lib_2.0.bb": 'inherit base\ninclude common.inc\n',
}


def _repo(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def test_forked_files_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(tmp_path)
    if not BitBakeAnalyzer()._check_grammar_available():  # pragma: no cover - grammar missing
        pytest.skip("bitbake grammar not available")
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(BitBakeAnalyzer().analyze(repo))
    assert serial["edges"], "the tree draws edges"
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked_workers.stats.update(workers=0, failed=0)
        assert output_of(BitBakeAnalyzer().analyze(repo)) == serial
        assert forked_workers.stats["workers"] and not forked_workers.stats["failed"]


def test_a_worker_starts_from_an_empty_store() -> None:
    bitbake._pending_ref_store["left/by/an/earlier.bb"] = []
    state = BitBakeAnalyzer().fresh_pass1_state()
    assert state == {} and state is bitbake._pending_ref_store
