# SPDX-License-Identifier: AGPL-3.0-or-later
"""The explicit Pass-1 facts of ``TreeSitterAnalyzer`` (``pass2_facts``,
``extract_file_edges``, ``merge_file_effects``).

An analyzer that declares its facts gets them once, between the passes; each
file's Pass 2 goes through ``extract_file_edges`` with them, and its effects
are merged in file order, only for files whose Pass 2 finished. One that
declares none keeps the ``extract_edges_from_file`` path.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import MagicMock

from hypergumbo_core.analyze.base import FileAnalysis, TreeSitterAnalyzer, make_symbol_id
from hypergumbo_core.ir import Edge, Span, Symbol


class _Stub(TreeSitterAnalyzer):
    """One function per file; no grammar needed."""

    lang = "stub"
    pass_id = "stub"
    pass_version = "test-0.1.0"
    file_patterns: ClassVar[list[str]] = ["*.stub"]
    grammar_module = "tree_sitter_stub"

    def _check_grammar_available(self) -> bool:
        return True

    def _create_parser(self) -> Any:
        parser = MagicMock()
        tree = MagicMock()
        tree.root_node.children = []
        tree.root_node.end_point = (0, 0)
        tree.root_node.has_error = False
        tree.root_node.named_descendant_for_point_range.return_value = None
        parser.parse.return_value = tree
        return parser

    def extract_symbols_from_file(self, tree, source, file_path, rel_path, run):
        analysis = FileAnalysis()
        name = Path(rel_path).stem
        symbol = Symbol(
            id=make_symbol_id("stub", rel_path, 1, 1, name, "function"),
            name=name, kind="function", language="stub", path=rel_path,
            span=Span(start_line=1, start_col=0, end_line=1, end_col=0),
            origin=self.pass_id, origin_run_id=run.execution_id,
        )
        analysis.symbols.append(symbol)
        analysis.symbol_by_name[name] = symbol
        return analysis

    def extract_edges_from_file(
        self, tree, source, file_path, rel_path, local_symbols,
        global_symbols, run, import_aliases, resolver,
    ):
        (symbol,) = local_symbols.values()
        return [Edge.create(
            src=symbol.id, dst=symbol.id, edge_type="calls", line=1,
            origin=self.pass_id, origin_run_id=run.execution_id,
        )]


class _Declares(_Stub):
    """Declares its facts and leaves one effect per file."""

    declares_pass2_facts = True

    def __init__(self, fail_on: str = "") -> None:
        self.fail_on = fail_on
        self.facts_asked = 0
        self.merged: list[str] = []

    def pass2_facts(self) -> Any:
        self.facts_asked += 1
        return {"prefix": "seen:"}

    def extract_file_edges(
        self, facts, tree, source, file_path, rel_path, local_symbols,
        global_symbols, run, import_aliases, resolver,
    ):
        if rel_path == self.fail_on:
            raise ValueError("broken file")
        edges = self.extract_edges_from_file(
            tree, source, file_path, rel_path, local_symbols,
            global_symbols, run, import_aliases, resolver,
        )
        return edges, facts["prefix"] + rel_path

    def merge_file_effects(self, facts, effects) -> None:
        self.merged.append(effects)


def _repo(tmp_path: Path, names: list[str]) -> Path:
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    return tmp_path


def test_declared_facts_are_asked_once_and_effects_merge_in_file_order(tmp_path: Path) -> None:
    repo = _repo(tmp_path, ["a.stub", "b.stub", "c.stub"])
    analyzer = _Declares()
    result = analyzer.analyze(repo)
    assert analyzer.facts_asked == 1
    order = [Path(s.path).name for s in result.symbols]
    assert analyzer.merged == [f"seen:{name}" for name in order]
    assert len(result.edges) == 3


def test_a_file_whose_pass_2_raises_merges_no_effects(tmp_path: Path) -> None:
    repo = _repo(tmp_path, ["a.stub", "b.stub", "c.stub"])
    analyzer = _Declares(fail_on="b.stub")
    result = analyzer.analyze(repo)
    assert "seen:b.stub" not in analyzer.merged
    assert len(analyzer.merged) == 2
    assert len(result.edges) == 2
    assert len(result.symbols) == 3  # Pass 1 finished the file's symbols


def test_defaults_delegate_to_extract_edges_from_file(tmp_path: Path) -> None:
    """An analyzer that declares facts but keeps the default per-file
    methods gets its edges from ``extract_edges_from_file`` and no effects."""

    class _FactsOnly(_Stub):
        declares_pass2_facts = True

        def pass2_facts(self) -> Any:
            return ()

    repo = _repo(tmp_path, ["a.stub", "b.stub"])
    analyzer = _FactsOnly()
    assert len(analyzer.analyze(repo).edges) == 2
    assert analyzer.merge_file_effects((), None) is None


def test_undeclared_facts_keep_the_serial_path(tmp_path: Path) -> None:
    repo = _repo(tmp_path, ["a.stub"])
    analyzer = _Stub()
    assert analyzer.pass2_facts() is None
    assert len(analyzer.analyze(repo).edges) == 1


def test_a_bundle_without_the_declaration_is_never_asked_for(
    tmp_path: Path, monkeypatch,
) -> None:
    """Whether Pass 2 forks is ``forks_pass2``'s answer, not what
    ``pass2_facts`` returns: an override that returns a bundle without
    ``declares_pass2_facts`` is not called, and Pass 2 runs here."""
    import hypergumbo_core.forked_workers as fw

    class _Undeclared(_Declares):
        declares_pass2_facts = False

    monkeypatch.setattr(fw, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "3")
    analyzer = _Undeclared()
    assert not analyzer.forks_pass2()
    result = analyzer.analyze(_repo(tmp_path, ["a.stub", "b.stub"]))
    assert analyzer.facts_asked == 0 and analyzer.merged == []
    assert len(result.edges) == 2


class _Parallel(_Declares):
    """Effects carry the pid of the process that ran the file, so a test can
    see the work was shared; edges and merge order must not show it."""

    def extract_file_edges(self, facts, tree, source, file_path, rel_path, *rest):
        edges, effect = super().extract_file_edges(facts, tree, source, file_path, rel_path, *rest)
        return edges, (effect, os.getpid())

    def merge_file_effects(self, facts, effects) -> None:
        effect, pid = effects
        self.merged.append(effect)
        self.pids.add(pid)


def _analyze_with_workers(
    monkeypatch, repo: Path, workers: str, fail_on: str = "",
) -> tuple[_Parallel, Any]:
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
    analyzer = _Parallel(fail_on=fail_on)
    analyzer.pids = set()
    return analyzer, analyzer.analyze(repo)


def _canonical(result: Any) -> tuple[list[str], list[str], list[dict[str, str]]]:
    return (
        [e.id for e in result.edges],
        [s.id for s in result.symbols],
        list(result.run.failed_files),
    )


def test_pass_2_in_forked_workers_gives_the_serial_output(tmp_path: Path, monkeypatch) -> None:
    import hypergumbo_core.forked_workers as fw

    monkeypatch.setattr(fw, "MIN_ITEMS_PER_WORKER", 1)
    repo = _repo(tmp_path, [f"f{i:02d}.stub" for i in range(12)])
    serial, serial_result = _analyze_with_workers(monkeypatch, repo, "1", fail_on="f05.stub")
    forked, forked_result = _analyze_with_workers(monkeypatch, repo, "3", fail_on="f05.stub")
    assert serial.pids == {os.getpid()}
    assert len(forked.pids) == 3 and os.getpid() not in forked.pids
    assert forked.merged == serial.merged
    assert _canonical(forked_result) == _canonical(serial_result)
    assert [f["path"] for f in forked_result.run.failed_files] == ["f05.stub"]


def test_a_failed_worker_share_runs_in_the_main_process(tmp_path: Path, monkeypatch) -> None:
    import hypergumbo_core.analyze.base as base
    import hypergumbo_core.forked_workers as fw

    monkeypatch.setattr(fw, "MIN_ITEMS_PER_WORKER", 1)
    real_fork_map = base.fork_map

    def first_share_lost(work, n):
        results = real_fork_map(work, n)
        results[0] = None
        return results

    monkeypatch.setattr(base, "fork_map", first_share_lost)
    repo = _repo(tmp_path, [f"f{i:02d}.stub" for i in range(6)])
    serial, serial_result = _analyze_with_workers(monkeypatch, repo, "1")
    forked, forked_result = _analyze_with_workers(monkeypatch, repo, "2")
    assert os.getpid() in forked.pids and len(forked.pids) == 2
    assert forked.merged == serial.merged
    assert _canonical(forked_result) == _canonical(serial_result)


# -- Pass 1 in forked workers ----------------------------------------------

from hypergumbo_core.analyze.base import _contiguous_shares  # noqa: E402


def test_contiguous_shares_cover_every_item_once_in_order() -> None:
    for sizes, shares in [
        ([5] * 10, 3), ([100, 1, 1, 1, 1, 1], 3), ([0] * 5, 2), ([7], 4),
        ([1, 2, 3, 4, 5, 6, 7, 8], 8), ([3, 3], 2),
    ]:
        cuts = _contiguous_shares(sizes, shares)
        assert 1 <= len(cuts) <= shares
        assert [i for start, stop in cuts for i in range(start, stop)] == list(range(len(sizes)))
        assert all(start < stop for start, stop in cuts)
    even = _contiguous_shares([10] * 12, 3)
    assert even == [(0, 4), (4, 8), (8, 12)]


class _Accumulates(_Stub):
    """Pass 1 adds each file's name to a run list; ``post_process`` hands
    the list out as one symbol per entry, so its order is in the output."""

    declares_pass1_state = True

    def __init__(self, fail_on: str = "") -> None:
        self.fail_on = fail_on
        self.seen: list[str] = []

    def extract_symbols_from_file(self, tree, source, file_path, rel_path, run):
        self.seen.append(rel_path)
        if rel_path == self.fail_on:
            raise ValueError("broken file")
        return super().extract_symbols_from_file(tree, source, file_path, rel_path, run)

    def fresh_pass1_state(self) -> Any:
        self.seen = []
        return (self.seen, os.getpid())

    def merge_pass1_state(self, state) -> None:
        seen, pid = state
        self.seen.extend(seen)
        self.pids.add(pid)


def _pass1_run(monkeypatch, repo: Path, workers: str, **kw) -> tuple[_Accumulates, Any]:
    import hypergumbo_core.forked_workers as fw

    monkeypatch.setattr(fw, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
    analyzer = _Accumulates(**kw)
    analyzer.pids = set()
    return analyzer, analyzer.analyze(repo)


def test_pass_1_in_forked_workers_gives_the_serial_output(tmp_path: Path, monkeypatch) -> None:
    repo = _repo(tmp_path, [f"f{i:02d}.stub" for i in range(10)])
    serial, serial_result = _pass1_run(monkeypatch, repo, "1", fail_on="f04.stub")
    forked, forked_result = _pass1_run(monkeypatch, repo, "3", fail_on="f04.stub")
    assert serial.pids == set()  # never asked for fresh state
    assert len(forked.pids) == 3 and os.getpid() not in forked.pids
    assert forked.seen == serial.seen == [f"f{i:02d}.stub" for i in range(10)]
    assert _canonical(forked_result) == _canonical(serial_result)
    assert forked_result.run.files_analyzed == 9 and forked_result.run.files_skipped == 1


def test_a_failed_pass_1_share_is_read_in_the_main_process(tmp_path: Path, monkeypatch) -> None:
    import hypergumbo_core.analyze.base as base

    real_fork_map = base.fork_map

    def middle_share_lost(work, n):
        results = real_fork_map(work, n)
        results[1] = None
        return results

    monkeypatch.setattr(base, "fork_map", middle_share_lost)
    repo = _repo(tmp_path, [f"f{i:02d}.stub" for i in range(9)])
    serial, serial_result = _pass1_run(monkeypatch, repo, "1")
    forked, forked_result = _pass1_run(monkeypatch, repo, "3")
    assert len(forked.pids) == 2
    assert forked.seen == serial.seen
    assert _canonical(forked_result) == _canonical(serial_result)


def test_an_unreadable_file_is_skipped_by_a_worker(tmp_path: Path, monkeypatch) -> None:
    repo = _repo(tmp_path, [f"f{i:02d}.stub" for i in range(6)])
    real_read = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self.name == "f03.stub":
            raise PermissionError("not readable")
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    forked, result = _pass1_run(monkeypatch, repo, "2")
    assert len(forked.pids) == 2
    assert result.run.files_skipped == 1
    assert [f["path"] for f in result.run.failed_files] == ["f03.stub"]
    assert result.run.failed_files[0]["reason"].startswith("OSError")


def test_a_file_gone_after_listing_is_skipped_as_in_one_process(
    tmp_path: Path, monkeypatch,
) -> None:
    """The shares are cut by file size; a file deleted between the listing
    and that measuring counts as empty, keeps its place in its share, and
    is skipped as a serial run skips it, the other files merged in order."""
    repo = _repo(tmp_path, [f"f{i:02d}.stub" for i in range(6)])
    real_find = _Accumulates._find_source_files

    def find_then_delete(self, repo_root: Path):
        found = list(real_find(self, repo_root))
        gone = repo_root / "f02.stub"
        if gone.exists():
            gone.unlink()
        return found

    monkeypatch.setattr(_Accumulates, "_find_source_files", find_then_delete)
    forked, forked_result = _pass1_run(monkeypatch, repo, "2")
    assert len(forked.pids) == 2
    assert [f["path"] for f in forked_result.run.failed_files] == ["f02.stub"]
    (repo / "f02.stub").write_text("")
    serial, serial_result = _pass1_run(monkeypatch, repo, "1")
    assert serial.pids == set()
    assert _canonical(forked_result) == _canonical(serial_result)
    assert forked.seen == serial.seen
    assert forked_result.run.files_skipped == serial_result.run.files_skipped == 1


class _FileTables(_Stub):
    """Pass 2 of a file adds to a dict, a list and a set it never reads
    (``pass2_file_tables``); a file named ``bad.stub`` adds, then raises."""

    pass2_file_tables: ClassVar[tuple[str, ...]] = ("scopes", "contexts", "seen")

    def __init__(self) -> None:
        self.scopes: dict[str, str] = {}
        self.contexts: list[str] = []
        self.seen: set[str] = set()

    def extract_edges_from_file(
        self, tree, source, file_path, rel_path, local_symbols,
        global_symbols, run, import_aliases, resolver,
    ):
        assert not self.scopes and not self.contexts and not self.seen  # empty for each file
        self.scopes[rel_path] = f"scope of {rel_path}"
        self.contexts.append(rel_path)
        self.seen.add(rel_path)
        if rel_path == "bad.stub":
            raise ValueError("broken file")
        return super().extract_edges_from_file(
            tree, source, file_path, rel_path, local_symbols,
            global_symbols, run, import_aliases, resolver,
        )


def test_named_file_tables_are_each_files_effects(tmp_path: Path, monkeypatch) -> None:
    """Each file's Pass 2 starts its tables empty; what it adds joins the
    run's in file order, serially and in forked workers alike, and a file
    whose Pass 2 raises adds nothing (the run's tables are put back)."""
    import hypergumbo_core.forked_workers as fw

    monkeypatch.setattr(fw, "MIN_ITEMS_PER_WORKER", 1)
    repo = _repo(tmp_path, ["a.stub", "b.stub", "bad.stub", "c.stub", "d.stub"])
    runs = []
    for workers in ("1", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        analyzer = _FileTables()
        assert analyzer.pass2_facts() == ()
        result = analyzer.analyze(repo)
        runs.append((analyzer.scopes, analyzer.contexts, analyzer.seen, len(result.edges)))
    good = ["a.stub", "b.stub", "c.stub", "d.stub"]
    assert runs[0] == runs[1] == (
        {name: f"scope of {name}" for name in good}, good, set(good), 4,
    )
    assert list(runs[1][0]) == good
