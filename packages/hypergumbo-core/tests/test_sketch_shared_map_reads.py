# SPDX-License-Identifier: AGPL-3.0-or-later
"""``shared_map_reads``: one ``sketch`` command reads and prepares its survey once.

``cmd_sketch`` builds its sketch and the 4x and 16x comparison sketches from
one survey. Inside :func:`sketch.shared_map_reads` the survey is parsed once
and the budget-independent work on it is done once; the sketches must read
exactly as they do when every call does its own.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.sketch import (
    SketchStats,
    _peek_cached_results,
    _shared,
    generate_sketch,
    shared_map_reads,
)
from hypergumbo_core.sketch_embeddings import _get_results_cache_dir


def _write_survey(repo: Path, nodes: list[dict]) -> Path:
    cache_dir = _get_results_cache_dir(repo)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / "survey.json"
    scratch = cache_dir / ".survey.json.tmp"
    scratch.write_text(json.dumps({"nodes": nodes}))
    os.replace(scratch, target)  # published by rename, as the writer does
    return target


def test_survey_is_parsed_once_inside_the_scope(tmp_path: Path) -> None:
    _write_survey(tmp_path, [{"path": "a.py"}])
    with shared_map_reads():
        first = _peek_cached_results(tmp_path)
        second = _peek_cached_results(tmp_path)
    assert first is not None and first is second


def test_survey_is_parsed_per_call_outside_the_scope(tmp_path: Path) -> None:
    _write_survey(tmp_path, [{"path": "a.py"}])
    first = _peek_cached_results(tmp_path)
    second = _peek_cached_results(tmp_path)
    assert first == second and first is not second


def test_a_republished_survey_is_read_again(tmp_path: Path) -> None:
    _write_survey(tmp_path, [{"path": "a.py"}])
    with shared_map_reads():
        before = _peek_cached_results(tmp_path)
        _write_survey(tmp_path, [{"path": "b.py"}])
        after = _peek_cached_results(tmp_path)
    assert before is not None and after is not None
    assert before["nodes"][0]["path"] == "a.py"
    assert after["nodes"][0]["path"] == "b.py"


def test_shared_keys_by_anchor_identity_and_key() -> None:
    calls: list[int] = []

    def make() -> list[int]:
        calls.append(1)
        return [len(calls)]

    anchor, other = {"a": 1}, {"a": 1}
    with shared_map_reads():
        one = _shared("kind", anchor, ("k",), make)
        assert _shared("kind", anchor, ("k",), make) is one
        # An equal but different anchor, or another key, is built afresh.
        assert _shared("kind", other, ("k",), make) is not one
        assert _shared("kind", other, ("j",), make) == [3]
    assert _shared("kind", anchor, ("k",), make) == [4]


@pytest.fixture
def surveyed_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "core.py").write_text(
        '"""Core."""\n\n\ndef helper(x):\n    return x + 1\n\n\n'
        "def run(n):\n    return [helper(i) for i in range(n)]\n\n\n"
        "class Engine:\n    def start(self):\n        return run(3)\n"
    )
    (repo / "pkg" / "cli.py").write_text(
        "from pkg.core import Engine\n\n\ndef main():\n    Engine().start()\n"
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_core.py").write_text(
        "from pkg.core import helper\n\n\ndef test_helper():\n    assert helper(1) == 2\n"
    )
    (repo / "README.md").write_text("# Demo\n\nA small demo package.\n")
    assert main(["survey", str(repo)]) == 0
    return repo


@pytest.mark.parametrize("exclude_tests", [False, True])
def test_sketches_read_the_same_inside_the_scope(
    surveyed_repo: Path, exclude_tests: bool,
) -> None:
    budgets = (300, 1200, 4800, 19200)

    def sketches() -> list[tuple[str, dict]]:
        out = []
        for budget in budgets:
            stats = SketchStats()
            text = generate_sketch(
                surveyed_repo, max_tokens=budget, exclude_tests=exclude_tests,
                with_source=True, stats_out=stats,
            )
            out.append((text, stats.to_dict()))
        return out

    alone = sketches()
    with shared_map_reads():
        shared = sketches()
    assert shared == alone


def test_comparison_sketches_reuse_the_prepared_map(
    surveyed_repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hypergumbo_core import sketch as sketch_module

    built: list[int] = []
    real = sketch_module._map_analysis

    def counting(*args, **kwargs):
        built.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(sketch_module, "_map_analysis", counting)
    with shared_map_reads():
        for budget in (1200, 4800, 19200):
            generate_sketch(surveyed_repo, max_tokens=budget)
    assert len(built) == 1
    for budget in (1200, 4800):
        generate_sketch(surveyed_repo, max_tokens=budget)
    assert len(built) == 3


def test_in_degree_of_files_sums_symbols_in_the_given_files(tmp_path: Path) -> None:
    from hypergumbo_core.ir import Span, Symbol
    from hypergumbo_core.sketch import _in_degree_of_files

    def sym(sid: str, path: str) -> Symbol:
        return Symbol(id=sid, name=sid, kind="function", language="python",
                      path=path, span=Span(1, 2, 0, 0))

    symbols = [sym("a", "x.py"), sym("b", "x.py"), sym("c", "y.py"), sym("d", "")]
    degree = {"a": 2, "b": 3, "c": 5, "d": 7}
    assert _in_degree_of_files(symbols, degree, tmp_path, {str(tmp_path / "x.py")}) == 5
    assert _in_degree_of_files(
        symbols, degree, tmp_path, {str(tmp_path / "x.py"), str(tmp_path / "y.py")},
    ) == 10


def test_a_cached_survey_kept_only_as_gz_is_read(tmp_path: Path) -> None:
    """The finder returns ``survey.json.gz`` when no plain file is there, so the
    reader has to read it: a miss here makes ``sketch`` analyse again, silently."""
    import gzip

    plain = _write_survey(tmp_path, [{"path": "a.py"}])
    packed = plain.with_name(plain.name + ".gz")
    packed.write_bytes(gzip.compress(plain.read_bytes()))
    plain.unlink()

    cached = _peek_cached_results(tmp_path)
    assert cached is not None and cached["nodes"][0]["path"] == "a.py"


def test_sketch_reuses_a_cache_entry_kept_only_as_gz(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Through the command: nothing is analysed and no plain survey is written back."""
    import gzip

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("def f():\n    return 1\n")
    plain = _write_survey(repo, [])
    packed = plain.with_name(plain.name + ".gz")
    packed.write_bytes(gzip.compress(plain.read_bytes()))
    plain.unlink()

    analysed: list[object] = []

    def analysis(*args: object, **kwargs: object) -> None:
        analysed.append(args)  # recorded, not raised: an error here could be swallowed

    monkeypatch.setattr("hypergumbo_core.cli.run_behavior_map", analysis)
    assert main(["sketch", str(repo)]) == 0
    capsys.readouterr()
    assert analysed == [], "sketch analysed again although the cache entry holds a survey"
    assert not plain.exists(), "a plain survey was written beside the compressed one"
