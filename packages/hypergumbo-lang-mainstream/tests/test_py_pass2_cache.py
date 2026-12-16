# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Python analyzer's second-pass reuse (ADR-0068 step 9).

With ``HYPERGUMBO_PY_PASS2_CACHE`` naming a directory, each file's second-pass
edges are stored with the reads that pass made of other files' tables
(:mod:`hypergumbo_core.recorded_reads`). A later run reuses them when the
file's bytes are unchanged and every recorded read answers the same; when
the reads answer the same except for the locations of nodes that moved, it
reuses them with those nodes' ids re-pointed. Pinned here: every reused
result equals what a cold run gives on the same tree, field for field; an
edit that changes what a file read redoes that file; and a damaged entry is
a miss.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hypergumbo_lang_mainstream import py

_FILES = {
    "pkg/__init__.py": "from .core import helper\n",
    "pkg/core.py": (
        "def helper(x):\n"
        "    return twice(x)\n\n\n"
        "def twice(v):\n"
        "    return v * 2\n\n\n"
        "class Box:\n"
        "    def go(self):\n"
        "        return helper(self)\n"
    ),
    "main.py": "from pkg import helper\nfrom pkg.core import Box\n\n\ndef run():\n    Box().go()\n    return helper(1)\n",
    "other.py": "import os\n\n\ndef alone():\n    return os.getcwd()\n",
}


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _edges(result: Any) -> list[dict[str, Any]]:
    out = []
    for edge in result.edges:
        row = edge.to_dict()
        assert row.pop("origin_run_id") == result.run.execution_id
        out.append(row)
    return out


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(py.PASS2_CACHE_ENV, str(tmp_path / "cache"))
    py.PASS2_CACHE_STATS.clear()
    return tmp_path / "cache"


def _cold(root: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    with monkeypatch.context() as m:
        m.delenv(py.PASS2_CACHE_ENV, raising=False)
        return _edges(py.analyze_python(root))


def test_an_unchanged_tree_reuses_every_file_and_gives_the_cold_result(
        tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path / "repo", _FILES)
    cold = _cold(root, monkeypatch)
    assert _edges(py.analyze_python(root)) == cold
    assert py.PASS2_CACHE_STATS["miss"] == 4
    py.PASS2_CACHE_STATS.clear()
    assert _edges(py.analyze_python(root)) == cold
    assert py.PASS2_CACHE_STATS == {"hit": 4}


def test_a_moved_definition_re_points_the_callers_it_did_not_change(
        tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path / "repo", _FILES)
    py.analyze_python(root)
    (root / "pkg/core.py").write_text("# a comment that moves every line\n\n" + _FILES["pkg/core.py"])
    py.PASS2_CACHE_STATS.clear()
    warm = _edges(py.analyze_python(root))
    assert warm == _cold(root, monkeypatch)
    assert py.PASS2_CACHE_STATS["repointed"] >= 1
    assert py.PASS2_CACHE_STATS["miss"] == 1  # core.py itself


def test_an_edit_that_changes_what_a_file_read_redoes_it(
        tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path / "repo", _FILES)
    py.analyze_python(root)
    (root / "pkg/core.py").write_text(_FILES["pkg/core.py"].replace("twice", "thrice"))
    (root / "pkg/__init__.py").write_text("from .core import twice as helper\n")
    py.PASS2_CACHE_STATS.clear()
    warm = _edges(py.analyze_python(root))
    assert warm == _cold(root, monkeypatch)
    assert py.PASS2_CACHE_STATS["stale"] >= 1
    assert py.PASS2_CACHE_STATS["hit"] >= 1  # other.py read nothing that changed


def test_a_damaged_entry_is_a_miss_and_no_cache_stores_nothing(
        tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path / "repo", _FILES)
    py.analyze_python(root)
    for entry in cache.rglob("*.pickle"):
        entry.write_bytes(b"not a pickle")
    py.PASS2_CACHE_STATS.clear()
    assert _edges(py.analyze_python(root)) == _cold(root, monkeypatch)
    assert py.PASS2_CACHE_STATS == {"miss": 4}
    stored = sorted(cache.rglob("*.pickle"))
    monkeypatch.delenv(py.PASS2_CACHE_ENV)
    py.analyze_python(_tree(tmp_path / "plain", _FILES))
    assert sorted(cache.rglob("*.pickle")) == stored


def _edge(src: str, dst: str, **extra: Any) -> Any:
    from hypergumbo_core.ir import Edge

    return Edge.create(src, dst, "calls", 3, origin="python", origin_run_id="old", **extra)


def test_re_pointing_mints_ids_again_and_refuses_what_it_cannot_mint() -> None:
    from hypergumbo_core.recorded_reads import Repointer

    caller, old, new = ("python:a.py:1-4:run:function", "python:b.py:1-2:f:function",
                        "python:b.py:3-4:f:function")
    point = Repointer([caller, new, "python:c.py:1-1:g:function", "python:c.py:5-5:g:function"])
    [moved] = py._repointed([_edge(caller, old, derived_from=[old], meta={"via": old})], point, "run")
    assert (moved.dst, moved.derived_from, moved.meta, moved.origin_run_id) == (new, [new], {"via": new}, "run")
    assert moved.to_dict() == {**_edge(caller, new, derived_from=[new], meta={"via": new}).to_dict(),
                               "origin_run_id": "run"}
    assert py._repointed([_edge(caller, "python:c.py:9-9:g:function")], point, "run") is None
    odd_id = _edge(caller, old)
    odd_id.id = "edge:sha256:handmade"
    assert py._repointed([odd_id], point, "run") is None
    odd_key = _edge(caller, old)
    odd_key.edge_key = "edgekey:sha256:handmade"
    assert py._repointed([odd_key], point, "run") is None
    no_key = _edge(caller, old)
    no_key.edge_key = None
    [kept] = py._repointed([no_key], point, "run")
    assert kept.dst == new and kept.edge_key is None


def test_a_pass_whose_reads_do_not_pickle_is_not_stored(
        tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hypergumbo_core.recorded_reads import Repointer

    root = _tree(tmp_path / "repo", {"one.py": "def f():\n    return 1\n"})
    analysis, _ = py._extract_file_analysis(root / "one.py", root, None)
    assert analysis is not None

    class Index:
        def find(self, how: Any) -> int:
            return 1

    def compute(cross: dict[str, Any]) -> Any:
        cross["index"].find(lambda: None)
        return [], []

    assert py._pass2_cached(root / "one.py", analysis, (root, None), "run",
                            {"index": Index()}, compute, lambda: Repointer([])) == ([], [])
    assert not list(cache.rglob("*.pickle"))


def test_a_re_pointed_entry_is_stored_again_so_the_next_run_hits(
        tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path / "repo", _FILES)
    py.analyze_python(root)
    (root / "pkg/core.py").write_text("# a comment that moves every line\n\n" + _FILES["pkg/core.py"])
    py.analyze_python(root)
    py.PASS2_CACHE_STATS.clear()
    assert _edges(py.analyze_python(root)) == _cold(root, monkeypatch)
    assert py.PASS2_CACHE_STATS == {"hit": 4}
