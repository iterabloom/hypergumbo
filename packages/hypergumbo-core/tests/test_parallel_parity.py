# SPDX-License-Identifier: AGPL-3.0-or-later
"""``parallel_parity``: an analyzer's serial run and its forked runs, each in
a child process of its own, compared part by part; and the
``keeps_no_pass_state`` opt-in of ``TreeSitterAnalyzer`` it tries out.

The stub analyzers need no grammar: one symbol per file, one edge per file.
``_Numbering`` keeps a counter on ``self`` across Pass 1, the kind of state a
survey of the code can miss and the comparison must catch.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import MagicMock

import pytest

from hypergumbo_core import forked_workers, parallel_parity
from hypergumbo_core.analyze.base import FileAnalysis, TreeSitterAnalyzer, make_symbol_id
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.parallel_parity import Mismatch, Report, Run, check, compare, output_of


class _Stub(TreeSitterAnalyzer):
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

    def _name(self, rel_path: str) -> str:
        return Path(rel_path).stem

    def extract_symbols_from_file(self, tree, source, file_path, rel_path, run):
        analysis = FileAnalysis()
        name = self._name(rel_path)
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


class _Stateless(_Stub):
    keeps_no_pass_state = True


class _Numbering(_Stub):
    """Numbers its symbols across the run: state Pass 1 keeps on ``self``."""

    def __init__(self) -> None:
        self.seen = 0

    def _name(self, rel_path: str) -> str:
        self.seen += 1
        return f"{Path(rel_path).stem}_{self.seen}"


class _WorkerOnly(BaseException):
    """Raised only in a forked worker, past ``skipping_failed_file``."""


class _FailsInWorkers(_Stateless):
    def fresh_pass1_state(self) -> Any:
        raise _WorkerOnly("no state here")


class _Raises(_Stub):
    def analyze(self, repo_root, max_files=None):  # type: ignore[override]
        raise RuntimeError("broken analyzer")


class _Skips(_Stub):
    def _check_grammar_available(self) -> bool:
        return False


class _Dies(_Stub):
    def analyze(self, repo_root, max_files=None):  # type: ignore[override]
        os._exit(3)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for i in range(5):
        (tmp_path / f"f{i}.stub").write_bytes(b"x")
    return tmp_path


def test_the_keeps_no_pass_state_opt_in_runs_both_passes_in_workers(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _Stateless().pass2_facts() == ()
    assert _Stateless().fresh_pass1_state() is None  # nothing to send back
    assert _Stub().pass2_facts() is None
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(_Stateless().analyze(repo))
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "2")
    forked = output_of(_Stateless().analyze(repo))
    assert forked_workers.stats == {"workers": 4, "failed": 0}  # Pass 1 and Pass 2
    assert forked == serial and len(serial["symbols"]) == 5


def test_a_stateless_analyzer_gives_the_serial_output(repo: Path) -> None:
    report = check(_Stateless, repo, (2, 3))
    assert report.verdict == "same", report.describe()
    assert [r.workers for r in report.runs] == [1, 2, 3]
    assert [r.forked for r in report.runs] == [0, 4, 6]
    assert report.describe().startswith("same: _Stateless on ")


def test_state_kept_on_self_shows_as_a_difference(repo: Path) -> None:
    report = check(_Numbering, repo, (2,), trial=True)
    assert report.verdict == "differs"
    (mismatch, *_) = report.mismatches[2]
    assert mismatch.part == "symbols"
    assert mismatch.only_serial and mismatch.only_forked
    text = report.describe()
    assert "symbols: " in text and "only in the serial run" in text
    assert "  serial: " in text and "  forked: " in text


def test_without_the_opt_in_nothing_forks(repo: Path) -> None:
    report = check(_Numbering, repo, (2,))
    assert report.verdict == "serial-only"
    assert "2 workers: forked 0, failed 0" in report.describe()


def test_a_failed_worker_is_reported_though_the_output_matches(repo: Path) -> None:
    report = check(_FailsInWorkers, repo, (2,))
    assert report.mismatches == {2: []}
    assert report.verdict == "fell-back"


def test_a_run_that_raises_is_an_error(repo: Path) -> None:
    report = check(_Raises, repo, (2,))
    assert report.verdict == "error"
    assert "RuntimeError: broken analyzer" in report.describe()
    assert report.mismatches == {}


def test_an_analyzer_that_skips_the_input_is_reported(repo: Path) -> None:
    report = check(_Skips, repo, (2,))
    assert report.verdict == "skipped"
    assert " 1 workers: skipped (" in report.describe()


def test_a_run_that_dies_is_an_error(repo: Path) -> None:
    report = check(_Dies, repo, (2,))
    assert report.verdict == "error"
    assert "the child died (exit status 3)" in report.runs[0].error


def test_compare_tells_order_from_content() -> None:
    serial = {"edges": ["a", "b", "c"]}
    assert compare(serial, {"edges": ["a", "b", "c"]}) == []
    (moved,) = compare(serial, {"edges": ["a", "c", "b"]})
    assert moved.order_from == 1
    assert moved.describe() == "edges: same items, in another order from item 1"
    (changed,) = compare(serial, {"edges": ["a", "b", "b", "d"]})
    assert (changed.only_serial, changed.only_forked) == (["c"], ["b", "d"])


def test_output_of_canonicalises_the_run_id_and_shared_back_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(forked_workers, "_SHARED_BACK", {"m:T": {"old": 1, "z": 2, "a": 3}})
    run = MagicMock(execution_id="run-123", failed_files=[{"path": "x", "why": "run-123"}],
                    warnings=["w"])
    result = MagicMock(symbols=[], edges=[], usage_contexts=[], run=run,
                       import_scopes={"f": "scope"})
    out = output_of(result, {"m:T": 1})
    assert out["failed_files"] == ['{"path": "x", "why": "RUN"}']
    assert out["shared_back"] == ['["m:T", "\'a\'", "3"]', '["m:T", "\'z\'", "2"]']
    assert out["import_scopes"] == ['["f", "\'scope\'"]']
    bare = MagicMock(symbols=[], edges=[], usage_contexts=[], run=None, import_scopes=None)
    assert output_of(bare)["failed_files"] == []


def test_a_report_with_no_forked_run_is_serial_only() -> None:
    assert Report("a", "r", [Run(1, output={})]).verdict == "serial-only"
    assert Mismatch("x", ["s"], []).describe().startswith("x: 1 only in the serial run")


def test_load_names_a_class(monkeypatch: pytest.MonkeyPatch) -> None:
    assert parallel_parity.load("hypergumbo_core.parallel_parity:Report") is Report
    monkeypatch.setattr(parallel_parity, "tree_sitter_analyzers", lambda: [_Stateless])
    assert parallel_parity.load("_Stateless") is _Stateless
    with pytest.raises(ValueError, match=r"module\.path:ClassName"):
        parallel_parity.load("NoSuchAnalyzer")


_TEST_MODULE = '''
import textwrap

SHARED = "int shared() { return 1; }\\n"


def make(tmp_path):
    (tmp_path / "a" / "one.c").write_text("int one(void) { return 1; }\\n" + "")
    (tmp_path / "Makefile").write_text(textwrap.dedent("""
        all:
            cc one.c
    """))
    (tmp_path / "data.bin").write_bytes(b"bytes here")
    (tmp_path / "two.c").write_text(SHARED)
    (tmp_path / "skip.c").write_text(f"{tmp_path}")
    (tmp_path / ".." / "out.c").write_text("escapes the tree")
    (tmp_path / "noname").write_text("not a file name")
    _write(tmp_path, "three.c", "int three(void) { return 3; }")
    _write(tmp_path, "short.c", "x")
    other(tmp_path, 3)


async def test_async(tmp_path):
    (tmp_path / "x.c").write_text("  int x;  ".strip())
'''


def test_harvest_writes_each_functions_files_together(tmp_path: Path) -> None:
    test_file = tmp_path / "test_c_sample.py"
    test_file.write_text(_TEST_MODULE)
    dest = tmp_path / "out"
    assert parallel_parity.harvest(test_file, dest) == 6
    made = dest / "test_c_sample" / "make"
    assert (made / "a" / "one.c").read_text() == "int one(void) { return 1; }\n"
    assert (made / "Makefile").read_text() == "\nall:\n    cc one.c\n"
    assert (made / "data.bin").read_text() == "bytes here"
    assert (made / "two.c").read_text() == "int shared() { return 1; }\n"
    assert (made / "three.c").exists()
    assert not (made / "skip.c").exists() and not (made / "short.c").exists()
    assert not (made / "noname").exists() and not (dest / "test_c_sample" / "out.c").exists()
    assert (dest / "test_c_sample" / "test_async" / "x.c").read_text() == "int x;"


def test_harvest_skips_a_name_the_file_system_refuses(tmp_path: Path) -> None:
    test_file = tmp_path / "test_long.py"
    test_file.write_text(
        "def make(p):\n    (p / 'a.c').write_text('int x;')\n"
        "    (p / 'a.c' / 'b.c').write_text('int x;')\n"
    )
    assert parallel_parity.harvest(test_file, tmp_path / "out") == 1


def test_test_files_of_finds_the_modules_about_the_analyzer(tmp_path: Path) -> None:
    source = tmp_path / "pkg" / "src" / "pkg_mod" / "zed.py"
    source.parent.mkdir(parents=True)
    source.write_text("class Zed:\n    pass\n")
    tests = tmp_path / "pkg" / "tests"
    tests.mkdir()
    for name in ("test_zed.py", "BRANCHES_test_zed_more.py", "test_other.py"):
        (tests / name).write_text("")
    cls = type("Zed", (), {})
    cls.__module__ = "fake_zed_module"
    fake = MagicMock(__file__=str(source))
    import sys

    sys.modules["fake_zed_module"] = fake
    try:
        found = parallel_parity.test_files_of(cls)
    finally:
        del sys.modules["fake_zed_module"]
    assert [p.name for p in found] == ["BRANCHES_test_zed_more.py", "test_zed.py"]


def test_tree_sitter_analyzers_reads_the_language_packages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entries = [
        MagicMock(load=lambda: [__name__, 7]),
        MagicMock(load=lambda: "not a list"),
    ]
    monkeypatch.setattr(parallel_parity.importlib.metadata, "entry_points",
                        lambda group: entries)
    found = parallel_parity.tree_sitter_analyzers()
    assert _Stateless in found and _Stub in found and TreeSitterAnalyzer not in found
    assert [c.__name__ for c in found] == sorted(c.__name__ for c in found)
    assert parallel_parity.opted_in(_Stateless) and not parallel_parity.opted_in(_Stub)


def test_main_exits_0_only_when_every_root_matches(
    repo: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    spec = f"{__name__}:_Stateless"
    assert parallel_parity.main([spec, "--root", str(repo), "--workers", "2"]) == 0
    assert capsys.readouterr().out.startswith("same: ")
    numbering = f"{__name__}:_Numbering"
    assert parallel_parity.main([numbering, "--root", str(repo), "--trial", "--workers", "2"]) == 1
    assert "differs: " in capsys.readouterr().out


def test_main_harvests_inputs_from_the_analyzers_tests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    tests = tmp_path / "test_stub.py"
    tests.write_text(
        "def make(p):\n" + "".join(
            f"    (p / 'f{i}.stub').write_text('stub file {i}')\n" for i in range(4)
        )
    )
    monkeypatch.setattr(parallel_parity, "tree_sitter_analyzers", lambda: [_Stateless, _Stub])
    monkeypatch.setattr(parallel_parity, "test_files_of",
                        lambda cls: [tests] if cls is _Stateless else [])
    assert parallel_parity.main(["--opted-in", "--workers", "2"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("same: _Stateless on ") and "_Stub " not in out
    assert parallel_parity.main(["--workers", "2"]) == 1
    assert "no input: _Stub (its tests write no files)" in capsys.readouterr().out


def test_files_in_workers_gives_each_items_outcome_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hypergumbo_core.analyze.base import file_outcome, files_in_workers
    from hypergumbo_core.ir import AnalysisRun

    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    run = AnalysisRun.create(pass_id="stub", version="0")

    def work(item: int) -> int:
        if item % 2:
            run.record_failed_file(f"f{item}", "odd")
            run.warnings.append(f"warned {item}")
        return item * 10

    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    assert files_in_workers(range(4), work, run) is None
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "2")
    outcomes = files_in_workers(list(range(4)), work, run)
    assert outcomes is not None and run.failed_files == [] and run.warnings == []
    assert [o[0] for o in outcomes] == [0, 10, 20, 30]
    outcomes[2] = None  # its worker failed: the item runs here
    got = [file_outcome(outcomes, i, i, work, run) for i in range(4)]
    assert got == [0, 10, 20, 30]
    assert [f["path"] for f in run.failed_files] == ["f1", "f3"]
    assert run.warnings == ["warned 1", "warned 3"]
    assert file_outcome(None, 0, 5, work, run) == 50


def test_an_analyzer_that_forks_only_its_pass_2_is_checked() -> None:
    """``opted_in`` reads the loop's own predicates, so an analyzer whose
    Pass 2 alone forks, by declaring its facts or naming its file tables,
    is checked; anything that is not an analyzer is not."""

    class _Pass2Facts(_Stub):
        declares_pass2_facts = True

    class _Pass2Tables(_Stub):
        pass2_file_tables: ClassVar[tuple[str, ...]] = ("scopes",)

    for cls in (_Pass2Facts, _Pass2Tables):
        assert cls.forks_pass2() and not cls.forks_pass1()
        assert parallel_parity.opted_in(cls)
    assert _Stateless.forks_pass1() and _Stateless.forks_pass2()
    assert not _Stub.forks_pass1() and not _Stub.forks_pass2()
    assert not parallel_parity.opted_in(int)


#: The methods a forked pass calls, by the predicate that says the pass forks.
_FORKED_PASS_METHODS = {
    "forks_pass1": ("fresh_pass1_state", "merge_pass1_state"),
    "forks_pass2": ("pass2_facts", "extract_file_edges", "merge_file_effects"),
}


def test_every_override_of_a_forked_pass_method_is_in_a_pass_that_forks() -> None:
    """The base loop calls these methods only for a pass that forks; an
    analyzer that overrides one in a pass that does not would have it
    silently ignored."""
    analyzers = parallel_parity.tree_sitter_analyzers()
    names = {cls.__name__ for cls in analyzers}
    assert {"CppAnalyzer", "ScalaAnalyzer", "OcamlAnalyzer"} <= names  # reach
    unused = [
        f"{cls.__name__}.{method}"
        for cls in analyzers
        for predicate, methods in _FORKED_PASS_METHODS.items()
        for method in methods
        if getattr(cls, method) is not getattr(TreeSitterAnalyzer, method)
        and not getattr(cls, predicate)()
    ]
    assert unused == []


def test_an_own_loop_that_forks_opts_in() -> None:
    class _OwnLoop(_Stub):
        own_loop_in_workers = True

    assert parallel_parity.opted_in(_OwnLoop)


def test_file_step_takes_its_records_back_out_of_the_run() -> None:
    from hypergumbo_core.analyze.base import add_step, file_step
    from hypergumbo_core.ir import AnalysisRun

    run = AnalysisRun.create(pass_id="stub", version="0")

    def broken() -> int:
        run.warnings.append("before the fall")
        raise RuntimeError("broken step")

    ok = file_step(run, "a.x", "edges", lambda: 7)
    failed = file_step(run, "b.x", "routes", broken)
    assert ok == (7, [], []) and run.failed_files == [] and run.warnings == []
    assert failed[0] is None and failed[2] == ["before the fall"]
    assert failed[1][0]["path"] == "b.x" and "routes" in failed[1][0]["reason"]
    assert add_step(run, failed) is None and add_step(run, ok) == 7
    assert [f["path"] for f in run.failed_files] == ["b.x"]
    assert run.warnings == ["before the fall"]
