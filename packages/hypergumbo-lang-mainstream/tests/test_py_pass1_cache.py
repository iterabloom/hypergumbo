# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Python analyzer's first-pass cache (ADR-0068 step 7, WI-kukor).

With ``HYPERGUMBO_PY_PASS1_CACHE`` naming a directory, each file's first-pass
result (its symbols, imports and the scope tables edge extraction reads) is
stored under a key of the file's bytes, its path, the source roots and the
analyzer identity, and a later run loads it instead of parsing and walking
the file again. What is pinned here: a warm run gives exactly what a cold run
gives, nested-function callers included (their table is keyed by AST nodes,
which a stored tree no longer has the same ids for); an edited file misses;
and with the variable unset nothing is stored.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream import py

_FILES = {
    "pkg/__init__.py": "from .core import helper\n",
    "pkg/core.py": (
        "def helper(x):\n"
        "    def inner(y):\n"
        "        return twice(y)\n"
        "    return inner(x)\n\n\n"
        "def twice(v):\n"
        "    return v * 2\n\n\n"
        "class Box:\n"
        "    class Meta:\n"
        "        ordering = twice(1)\n\n"
        "    def go(self):\n"
        "        return helper(self)\n"
    ),
    "main.py": "from pkg import helper\n\n\ndef run():\n    return helper(1)\n",
}


def _tree(root: Path) -> Path:
    for rel, text in _FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _shape(result) -> tuple[list[tuple], list[tuple]]:
    symbols = sorted((s.id, s.name, s.kind, s.path, tuple(s.modifiers)) for s in result.symbols)
    edges = sorted((e.src, e.dst, e.edge_type, e.line) for e in result.edges)
    return symbols, edges


def test_a_warm_run_gives_what_a_cold_run_gives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = _tree(tmp_path / "repo")
    cold = _shape(py.analyze_python(root))
    cache = tmp_path / "cache"
    monkeypatch.setenv("HYPERGUMBO_PY_PASS1_CACHE", str(cache))
    py.PASS1_CACHE_STATS.clear()
    stored = _shape(py.analyze_python(root))
    assert py.PASS1_CACHE_STATS == {"miss": 3}
    py.PASS1_CACHE_STATS.clear()
    warm = _shape(py.analyze_python(root))
    assert py.PASS1_CACHE_STATS == {"hit": 3}
    assert stored == cold
    assert warm == cold
    # The nested caller and the class-body call kept their anchors.
    callers = {(src.rsplit(":", 2)[-2], dst.rsplit(":", 2)[-2]) for src, dst, _, _ in warm[1]}
    assert {("helper.inner", "twice"), ("Meta", "twice")} <= callers


def test_an_edited_file_misses_and_the_rest_hit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = _tree(tmp_path / "repo")
    monkeypatch.setenv("HYPERGUMBO_PY_PASS1_CACHE", str(tmp_path / "cache"))
    py.analyze_python(root)
    (root / "main.py").write_text("from pkg import helper\n\n\ndef run():\n    return helper(2)\n")
    py.PASS1_CACHE_STATS.clear()
    warm = _shape(py.analyze_python(root))
    assert py.PASS1_CACHE_STATS == {"hit": 2, "miss": 1}
    monkeypatch.delenv("HYPERGUMBO_PY_PASS1_CACHE")
    assert warm == _shape(py.analyze_python(root))


def test_a_damaged_entry_is_a_miss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = _tree(tmp_path / "repo")
    cache = tmp_path / "cache"
    monkeypatch.setenv("HYPERGUMBO_PY_PASS1_CACHE", str(cache))
    cold = _shape(py.analyze_python(root))
    for entry in cache.rglob("*.pickle"):
        entry.write_bytes(b"not a pickle")
    py.PASS1_CACHE_STATS.clear()
    assert _shape(py.analyze_python(root)) == cold
    assert py.PASS1_CACHE_STATS == {"miss": 3}


def test_without_the_variable_nothing_is_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = _tree(tmp_path / "repo")
    monkeypatch.delenv("HYPERGUMBO_PY_PASS1_CACHE", raising=False)
    py.PASS1_CACHE_STATS.clear()
    py.analyze_python(root)
    assert py.PASS1_CACHE_STATS == {}


def test_an_unreadable_file_is_reported_as_without_the_cache(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HYPERGUMBO_PY_PASS1_CACHE", str(tmp_path / "cache"))
    py.PASS1_CACHE_STATS.clear()
    analysis, reason = py._extract_file_analysis_cached(tmp_path / "gone.py", tmp_path, None)
    assert analysis is None and reason is not None and reason.startswith("FileNotFoundError")
    assert py.PASS1_CACHE_STATS == {} and not (tmp_path / "cache").exists()
