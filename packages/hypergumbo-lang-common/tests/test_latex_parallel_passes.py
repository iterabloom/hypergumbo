# SPDX-License-Identifier: AGPL-3.0-or-later
"""The LaTeX analyzer's own loop shares both passes among forked workers and
gives the serial output, failed files included; a file Pass 1 read crosses
from a worker without its tree, which Pass 2 parses again."""
from __future__ import annotations

import pickle
from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_common.latex as latex
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.latex import LatexAnalyzer, _LatexFile

FILES = {
    "main.tex": "\\documentclass{book}\n\\usepackage{mystyle}\n\\begin{document}\n"
                "\\input{chapters/intro}\n\\include{chapters/end}\n\\end{document}\n",
    "chapters/intro.tex": "\\chapter{Intro}\\label{ch:intro}\nSee \\ref{ch:end} and \\cite{knuth}.\n",
    "chapters/end.tex": "\\chapter{End}\\label{ch:end}\nBack to \\ref{ch:intro}.\n",
    "chapters/broken.tex": "\\section{Broken}\\label{sec:broken}\n",
    "chapters/noedges.tex": "\\section{No edges}\\label{sec:noedges}\n\\ref{sec:broken}\n",
    "mystyle.sty": "\\newcommand{\\foo}{bar}\n",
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
    real_symbols, real_edges = latex._extract_symbols_from_file, latex._extract_edges_from_file

    def symbols(rel_path, *rest):
        if rel_path.endswith("broken.tex"):
            raise RuntimeError("broken symbols")
        return real_symbols(rel_path, *rest)

    def edges(file_path, rel_path, *rest, **kw):
        if rel_path.endswith("noedges.tex"):
            raise RuntimeError("broken edges")
        return real_edges(file_path, rel_path, *rest, **kw)

    monkeypatch.setattr(latex, "_extract_symbols_from_file", symbols)
    monkeypatch.setattr(latex, "_extract_edges_from_file", edges)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = LatexAnalyzer().analyze(repo)
    serial = output_of(result)
    assert serial["edges"]
    assert [f["path"] for f in result.run.failed_files] == [
        "chapters/broken.tex", "chapters/noedges.tex",
    ]
    assert (result.run.files_analyzed, result.run.files_skipped) == (5, 1)
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = LatexAnalyzer().analyze(repo)
        assert output_of(forked) == serial
        assert (forked.run.files_analyzed, forked.run.files_skipped) == (5, 1)


def test_a_file_read_in_a_worker_is_parsed_again_for_its_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pass 1 in workers, Pass 2 here: the files arrive without their trees."""
    repo = _repo(tmp_path)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(LatexAnalyzer().analyze(repo))
    real = latex.files_in_workers
    calls: list[int] = []

    def first_round_only(items, work, run):
        calls.append(len(items))
        return real(items, work, run) if len(calls) == 1 else None

    monkeypatch.setattr(latex, "files_in_workers", first_round_only)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "2")
    assert output_of(LatexAnalyzer().analyze(repo)) == serial
    assert calls == [len(FILES), len(FILES)]


def test_a_file_record_crosses_without_its_tree() -> None:
    record = _LatexFile(Path("a.tex"), "a.tex", b"\\section{A}", [], tree=object())
    copy = pickle.loads(pickle.dumps(record))  # noqa: S301 - our own bytes
    assert copy.tree is None and copy.source == b"\\section{A}"
    assert record.tree is not None
