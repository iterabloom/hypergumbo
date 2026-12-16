# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fingerprint post-pass keeps what it computed for a file's bytes (ADR-0068).

``HYPERGUMBO_FINGERPRINT_CACHE`` names a directory. Each entry belongs to one
file's bytes under the analyzer identity and holds the fingerprint of every
span asked of those bytes, so a later run over the same bytes reads them back
instead of parsing and walking the file again. These tests check what a reader
of the output can see: the same fingerprints, served or recomputed.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core import fingerprint
from hypergumbo_core.fingerprint import FINGERPRINT_CACHE_ENV, stamp_symbol_fingerprints
from hypergumbo_core.ir import Span, Symbol

SOURCE = "def f():\n    return 1\n\n\ndef g(x):\n    return x + 2\n"


def _sym(path: str, start: int, end: int, name: str) -> Symbol:
    return Symbol(
        id=f"python:{path}:{start}-{end}:{name}:function",
        name=name,
        kind="function",
        language="python",
        path=path,
        span=Span(start_line=start, end_line=end, start_col=0, end_col=0),
    )


def _fresh() -> list[Symbol]:
    return [_sym("a.py", 1, 2, "f"), _sym("a.py", 5, 6, "g")]


def _forbid_compute(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("fingerprint computed instead of read back")

    monkeypatch.setattr(fingerprint, "_compute_fingerprint", refuse)


def _entries(cache: Path) -> list[Path]:
    return sorted(cache.rglob("*.json"))


def test_unchanged_bytes_are_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_text(SOURCE)
    cache = tmp_path / "cache"
    monkeypatch.setenv(FINGERPRINT_CACHE_ENV, str(cache))
    first = _fresh()
    stamp_symbol_fingerprints(first, tmp_path)
    assert all(s.fingerprint for s in first)
    assert len(_entries(cache)) == 1

    _forbid_compute(monkeypatch)
    second = _fresh()
    stamp_symbol_fingerprints(second, tmp_path)
    assert [s.fingerprint for s in second] == [s.fingerprint for s in first]


def test_matches_the_uncached_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_text(SOURCE)
    plain = _fresh()
    stamp_symbol_fingerprints(plain, tmp_path)
    monkeypatch.setenv(FINGERPRINT_CACHE_ENV, str(tmp_path / "cache"))
    for _ in range(2):
        cached = _fresh()
        stamp_symbol_fingerprints(cached, tmp_path)
        assert [s.fingerprint for s in cached] == [s.fingerprint for s in plain]


def test_edited_bytes_are_computed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_text(SOURCE)
    monkeypatch.setenv(FINGERPRINT_CACHE_ENV, str(tmp_path / "cache"))
    before = _fresh()
    stamp_symbol_fingerprints(before, tmp_path)
    (tmp_path / "a.py").write_text(SOURCE.replace("x + 2", "x + 3"))
    after = _fresh()
    stamp_symbol_fingerprints(after, tmp_path)
    assert after[0].fingerprint == before[0].fingerprint
    assert after[1].fingerprint != before[1].fingerprint


def test_a_new_span_is_computed_and_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_text(SOURCE)
    monkeypatch.setenv(FINGERPRINT_CACHE_ENV, str(tmp_path / "cache"))
    stamp_symbol_fingerprints([_sym("a.py", 1, 2, "f")], tmp_path)
    both = _fresh()
    stamp_symbol_fingerprints(both, tmp_path)
    _forbid_compute(monkeypatch)
    again = _fresh()
    stamp_symbol_fingerprints(again, tmp_path)
    assert [s.fingerprint for s in again] == [s.fingerprint for s in both]


def test_damaged_entry_is_computed_again_and_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_text(SOURCE)
    cache = tmp_path / "cache"
    monkeypatch.setenv(FINGERPRINT_CACHE_ENV, str(cache))
    good = _fresh()
    stamp_symbol_fingerprints(good, tmp_path)
    [entry] = _entries(cache)
    entry.write_text("{not json")
    redone = _fresh()
    stamp_symbol_fingerprints(redone, tmp_path)
    assert [s.fingerprint for s in redone] == [s.fingerprint for s in good]
    json.loads(entry.read_text())


def test_without_the_variable_nothing_is_written(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(SOURCE)
    syms = _fresh()
    stamp_symbol_fingerprints(syms, tmp_path)
    assert all(s.fingerprint for s in syms)
    assert not list(tmp_path.rglob("*.json"))


def test_unreadable_cache_directory_still_stamps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_text(SOURCE)
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the cache directory should be")
    monkeypatch.setenv(FINGERPRINT_CACHE_ENV, str(blocker / "cache"))
    syms = _fresh()
    stamp_symbol_fingerprints(syms, tmp_path)
    assert all(s.fingerprint for s in syms)
