# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/base.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/finalize.py
"""One file that raises costs that file, never the pass.

An analyzer that raised on one file lost every file of its language: the
exception escaped the pass, and ``all_analyzers`` recorded the whole pass as
crashed. ``skipping_failed_file`` is the per-file guard every loop over files
uses: it records the file in ``limits.failed_files`` with an
``analysis_error`` reason and a line on stderr, and the loop goes on. The
shared ``_analyze_body`` uses it for both passes: a file whose Pass 1 raised
adds no symbol and is counted skipped; a file whose Pass 2 raised keeps its
symbols and adds no edge or usage context. ``finalize`` reads either as a
partial result, and the CLI names the skipped files on stderr.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock

import pytest

from hypergumbo_core.analyze.base import (
    FILE_ERROR_REASON,
    FileAnalysis,
    MemoryPressureError,
    TreeSitterAnalyzer,
    failed_file_summary,
    make_symbol_id,
    record_file_error,
    skipping_failed_file,
)
from hypergumbo_core.finalize import _finalize_skipped_into_limits
from hypergumbo_core.ir import AnalysisRun, Edge, Span, Symbol, UsageContext
from hypergumbo_core.limits import Limits
from hypergumbo_core.yaml_catalogs import CatalogueError


def _run() -> AnalysisRun:
    return AnalysisRun.create(pass_id="stub", version="0")


def _deep(n: int) -> int:
    return 0 if n == 0 else 1 + _deep(n - 1)


class TestTheGuard:
    def test_an_exception_is_recorded_and_swallowed(self, capsys: pytest.CaptureFixture[str]) -> None:
        run = _run()
        with skipping_failed_file(run, "a.js", "symbols") as failure:
            raise ValueError("bad shape")
        assert failure.failed
        (record,) = run.failed_files
        assert record["path"] == "a.js"
        assert record["reason"].startswith(
            f"{FILE_ERROR_REASON}: symbols: ValueError: bad shape at test_file_failure_isolation.py:",
        )
        assert "[stub] skipped a.js: analysis_error: symbols: ValueError" in capsys.readouterr().err

    def test_a_recursion_error_is_recorded_where_it_recursed(self) -> None:
        run = _run()
        with skipping_failed_file(run, "a.js", "edges") as failure:
            _deep(sys.getrecursionlimit() + 10)
        assert failure.failed
        assert run.failed_files[0]["reason"].endswith(" _deep")
        assert ": RecursionError: " in run.failed_files[0]["reason"]

    def test_a_body_that_returns_is_not_a_failure(self) -> None:
        run = _run()
        with skipping_failed_file(run, "a.js", "symbols") as failure:
            pass
        assert not failure.failed
        assert run.failed_files == []

    @pytest.mark.parametrize("exc", [
        MemoryError(), MemoryPressureError("rss"), CatalogueError("bad catalogue"), KeyboardInterrupt(),
    ])
    def test_what_the_next_file_would_meet_too_is_not_contained(self, exc: BaseException) -> None:
        run = _run()
        with pytest.raises(type(exc)):
            with skipping_failed_file(run, "a.js", "symbols"):
                raise exc
        assert run.failed_files == []

    def test_a_long_message_is_cut(self) -> None:
        run = _run()
        reason = record_file_error(run, "a.js", "symbols", ValueError("x" * 1000))
        assert "x" * 300 + "..." in reason and "x" * 301 not in reason
        # Never raised, so no traceback: no place.
        assert reason.endswith("...")


class _Analyzer(TreeSitterAnalyzer):
    """Two-pass stub: ``bad.stub`` raises in the pass named by ``fail_in``."""

    lang = "stub"
    pass_id = "stub"
    pass_version = "test"
    file_patterns: ClassVar[list[str]] = ["*.stub"]
    grammar_module = "tree_sitter_stub"
    fail_in = "symbols"

    def _check_grammar_available(self) -> bool:
        return True

    def _create_parser(self) -> object:
        parser = MagicMock()
        tree = MagicMock()
        tree.root_node.children = []
        tree.root_node.end_point = (0, 0)
        tree.root_node.has_error = False
        # No node at a symbol's position: from a node it finds, the docstring
        # walk climbs until None, which a MagicMock never answers.
        tree.root_node.named_descendant_for_point_range.return_value = None
        parser.parse.return_value = tree
        return parser

    def extract_symbols_from_file(self, tree, source, file_path, rel_path, run):  # type: ignore[no-untyped-def]
        if self.fail_in == "symbols" and rel_path == "bad.stub":
            _deep(sys.getrecursionlimit() + 10)
        analysis = FileAnalysis()
        name = Path(rel_path).stem
        sym = Symbol(
            id=make_symbol_id("stub", rel_path, 1, 1, name, "function"), name=name,
            kind="function", language="stub", path=rel_path,
            span=Span(start_line=1, start_col=0, end_line=1, end_col=0),
            origin="stub", origin_run_id=run.execution_id,
        )
        analysis.symbols.append(sym)
        analysis.symbol_by_name[name] = sym
        return analysis

    def extract_edges_from_file(  # type: ignore[no-untyped-def]
        self, tree, source, file_path, rel_path, local_symbols, global_symbols, run,
        import_aliases, resolver,
    ):
        sym = next(iter(local_symbols.values()))
        return [Edge.create(
            src=sym.id, dst=sym.id, edge_type="calls", line=1,
            origin="stub", origin_run_id=run.execution_id,
        )]

    def extract_usage_contexts_from_file(self, tree, source, file_path, symbol_by_name):  # type: ignore[no-untyped-def]
        if self.fail_in == "contexts" and file_path.name == "bad.stub":
            raise ValueError("refused")
        sym = next(iter(symbol_by_name.values()))
        return [UsageContext.create(
            kind="call", context_name="x", position="args[0]", path=sym.path,
            span=sym.span, symbol_ref=sym.id,
        )]


def _repo(tmp_path: Path) -> Path:
    for name in ("bad", "good"):
        (tmp_path / f"{name}.stub").write_text("x")
    return tmp_path


class TestTheSharedLoop:
    def test_a_file_whose_symbols_raise_is_skipped(self, tmp_path: Path) -> None:
        result = _Analyzer().analyze(_repo(tmp_path))
        assert {s.path for s in result.symbols} == {"good.stub"}
        assert {e.src.split(":")[1] for e in result.edges} == {"good.stub"}
        assert result.run.files_analyzed == 1
        assert result.run.files_skipped == 1
        (record,) = result.run.failed_files
        assert record["path"] == "bad.stub"
        assert record["reason"].startswith(f"{FILE_ERROR_REASON}: symbols: RecursionError")

    def test_a_file_whose_edges_raise_keeps_its_symbols(self, tmp_path: Path) -> None:
        analyzer = _Analyzer()
        analyzer.fail_in = "contexts"
        result = analyzer.analyze(_repo(tmp_path))
        assert {s.path for s in result.symbols} == {"bad.stub", "good.stub"}
        # Neither the edges computed before the raise nor the contexts.
        assert {e.src.split(":")[1] for e in result.edges} == {"good.stub"}
        assert {u.path for u in result.usage_contexts} == {"good.stub"}
        assert result.run.files_analyzed == 2
        assert result.run.files_skipped == 0
        assert result.run.failed_files[0]["reason"].startswith(
            f"{FILE_ERROR_REASON}: edges: ValueError: refused",
        )


class TestTheUserIsTold:
    def test_finalize_reads_an_edge_failure_as_a_partial_result(self, tmp_path: Path) -> None:
        limits = Limits()
        limits.add_failed_file("a.js", f"{FILE_ERROR_REASON}: edges: ValueError: x", "javascript")
        ctx = MagicMock()
        ctx.analysis_runs = [{"pass": "javascript", "files_skipped": 0}]
        ctx.limits = limits
        ctx.behavior_map = {}
        _finalize_skipped_into_limits(ctx)
        assert limits.partial_results_reason == "some files skipped during analysis"

    def test_a_partial_parse_alone_is_no_partial_result(self, tmp_path: Path) -> None:
        limits = Limits()
        limits.add_failed_file("a.js", "partial_parse: 1 damaged node(s)", "javascript")
        ctx = MagicMock()
        ctx.analysis_runs = [{"pass": "javascript", "files_skipped": 0}]
        ctx.limits = limits
        ctx.behavior_map = {}
        _finalize_skipped_into_limits(ctx)
        assert limits.partial_results_reason == ""

    def test_the_summary_names_the_skipped_files(self) -> None:
        records = [
            {"path": "p.js", "reason": "partial_parse: 1 damaged node(s)", "analyzer": "javascript"},
            *({"path": f"f{i}.js", "reason": f"{FILE_ERROR_REASON}: symbols: RecursionError: deep",
               "analyzer": "javascript"} for i in range(7)),
        ]
        line = failed_file_summary(records)
        assert line is not None
        assert line.startswith("[files] 7 file(s) skipped")
        assert "f0.js (javascript: RecursionError)" in line
        assert "f4.js" in line and "f5.js" not in line
        assert line.endswith(", and 2 more")
        assert "p.js" not in line

    def test_no_summary_without_a_skipped_file(self) -> None:
        assert failed_file_summary([{"path": "p.js", "reason": "partial_parse: 1"}]) is None


def test_a_survey_reports_a_skipped_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """End to end: the record a pass makes reaches ``limits.failed_files``,
    sets ``partial_results_reason`` and is named on stderr at the end."""
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    from hypergumbo_core.analyze.base import AnalysisResult
    from hypergumbo_core.cli import cmd_run

    (tmp_path / "ok.c").write_text("int main(void){return 0;}\n")
    run = AnalysisRun.create(pass_id="c", version="test")
    run.files_analyzed = 1
    run.record_failed_file("deep.c", f"{FILE_ERROR_REASON}: symbols: RecursionError: deep")
    args = SimpleNamespace(path=str(tmp_path), out=str(tmp_path / "results.json"))
    with patch("hypergumbo_lang_mainstream.c.analyze_c", return_value=AnalysisResult(run=run)):
        assert cmd_run(args) == 0
    limits = json.loads((tmp_path / "results.json").read_text())["limits"]
    assert [f["path"] for f in limits["failed_files"] if f["reason"].startswith(FILE_ERROR_REASON)] == [
        "deep.c",
    ]
    assert limits["partial_results_reason"] == "some files skipped during analysis"
    assert "[files] 1 file(s) skipped, in whole or in part, because their analysis raised" in (
        capsys.readouterr().err
    )
