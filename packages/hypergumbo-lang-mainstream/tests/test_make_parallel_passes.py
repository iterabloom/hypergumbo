# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Makefile analyzer shares both passes among forked workers and gives
the serial output: a worker's file comes back with its symbols, its facts and
its ``includes`` edges but without its tree, and pass 2 parses the file
again where it reads the ``$(call ...)`` sites."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.make import MakeAnalyzer, _MakeFile, _make_root

FILES = {
    "Makefile": "include rules.mk\nall: build test\nbuild: lib\n\t$(call log,build)\n"
                "test: build\n\t$(call log,test)\n",
    "rules.mk": "define log\n\t@echo $(1)\nendef\nlib:\n\t$(call log,lib)\n",
    "sub/Makefile": "all: sub\nsub:\n\t$(call log,sub)\n",
    "pkg/foo.mk": "FOO_DEPS = bar\nfoo: bar\nbar:\n",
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
    result = MakeAnalyzer().analyze(tmp_path)
    serial = output_of(result)
    kinds = {e.edge_type for e in result.edges}
    assert {"includes", "depends_on", "calls"} <= kinds
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = MakeAnalyzer().analyze(tmp_path)
        assert output_of(forked) == serial
        assert (forked.run.files_analyzed, forked.run.files_skipped) == (4, 0)
    assert forked_workers.stats["workers"] >= 8 and forked_workers.stats["failed"] == 0


def test_a_file_from_a_worker_is_sent_without_its_tree_and_parsed_again() -> None:
    analyzer = MakeAnalyzer()
    parser = analyzer._create_parser()
    source = b"all:\n\t$(call f)\n"
    info = _MakeFile("Makefile", source, parser.parse(source).root_node)
    state = info.__getstate__()
    assert state["root"] is None
    sent = _MakeFile.__new__(_MakeFile)
    sent.__dict__.update(state)
    assert _make_root(sent, parser).type == info.root.type
    assert sent.root is not None
