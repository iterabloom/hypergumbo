# SPDX-License-Identifier: AGPL-3.0-or-later
"""Markdown and requirements files give the same output with Pass 1 in
forked workers as in one process. Each keeps the edges Pass 1 finds in
``_pending_edges``: a worker starts it empty and its edges join the run's
in file order. The forked runs here are in this process, so the merge is
measured; a worker's fresh state is checked directly."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.markdown import MarkdownAnalyzer
from hypergumbo_lang_mainstream.requirements import RequirementsAnalyzer

TREES: dict[type, dict[str, str]] = {
    MarkdownAnalyzer: {
        "README.md": "# Demo\n\nSee [the guide](docs/guide.md) and [usage](docs/usage.md).\n",
        "docs/guide.md": "# Guide\n\nBack to [the readme](../README.md).\n",
        "docs/usage.md": "# Usage\n\nRead [the guide](guide.md#setup) first.\n",
        "docs/faq.md": "# FAQ\n\n[Home](https://example.org) and [usage](usage.md).\n",
    },
    RequirementsAnalyzer: {
        "requirements.txt": "-r requirements-base.txt\nrequests>=2.0\n",
        "requirements-base.txt": "pyyaml==6.0\nclick\n",
        "requirements-dev.txt": "-r requirements.txt\npytest[cov]>=7; python_version >= '3.10'\n",
        "docs/requirements.txt": "sphinx\n",
    },
}


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


@pytest.mark.parametrize("analyzer", list(TREES), ids=lambda a: a.__name__)
def test_forked_files_give_the_serial_output(
    analyzer: type, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(tmp_path, TREES[analyzer])
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(analyzer().analyze(repo))
    assert serial["edges"], "the tree draws edges"
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked_workers.stats.update(workers=0, failed=0)
        assert output_of(analyzer().analyze(repo)) == serial
        assert forked_workers.stats["workers"] and not forked_workers.stats["failed"]


@pytest.mark.parametrize("analyzer", list(TREES), ids=lambda a: a.__name__)
def test_a_worker_starts_from_empty_state_on_self(analyzer: type) -> None:
    instance = analyzer()
    instance._pending_edges = ["left by an earlier run"]
    state = instance.fresh_pass1_state()
    assert state == [] and state is instance._pending_edges
