# SPDX-License-Identifier: AGPL-3.0-or-later
"""A linker's per-file extraction kept across runs by the text (ADR-0068).

``HYPERGUMBO_LINKER_EXTRACT_CACHE`` names a directory. ``kept_extract`` keeps
what an extraction returned for a text under the extraction's name and the
analyzer identity, and hands it back for the same text later without running
the extraction.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.kept_extract import LINKER_EXTRACT_CACHE_ENV, kept_extract


def _count(text: str) -> tuple[int, str]:
    return (len(text), text.upper())


def _refuse(_text: str) -> tuple[int, str]:
    raise AssertionError("extracted again instead of read back")


def _files(cache: Path) -> list[Path]:
    return sorted(p for p in cache.rglob("*") if p.is_file())


@pytest.fixture()
def kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache = tmp_path / "kept"
    monkeypatch.setenv(LINKER_EXTRACT_CACHE_ENV, str(cache))
    return cache


def test_same_text_is_read_back(kept: Path) -> None:
    assert kept_extract("demo", "abc", _count) == (3, "ABC")
    assert kept_extract("demo", "abc", _refuse) == (3, "ABC")
    assert len(_files(kept)) == 1


def test_other_text_or_name_is_extracted(kept: Path) -> None:
    kept_extract("demo", "abc", _count)
    assert kept_extract("demo", "abcd", _count) == (4, "ABCD")
    assert kept_extract("other", "abc", lambda t: t * 2) == "abcabc"
    assert len(_files(kept)) == 3


def test_damaged_entry_is_extracted_again_and_replaced(kept: Path) -> None:
    kept_extract("demo", "abc", _count)
    [entry] = _files(kept)
    entry.write_bytes(b"not a pickle")
    assert kept_extract("demo", "abc", _count) == (3, "ABC")
    assert kept_extract("demo", "abc", _refuse) == (3, "ABC")


def test_unpicklable_value_is_returned_and_not_kept(kept: Path) -> None:
    value = kept_extract("demo", "abc", lambda t: lambda: t)
    assert value() == "abc"
    assert _files(kept) == []


def test_without_the_variable_nothing_is_kept(tmp_path: Path) -> None:
    assert kept_extract("demo", "abc", _count) == (3, "ABC")
    assert list(tmp_path.iterdir()) == []


def test_unwritable_directory_still_extracts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the directory should be")
    monkeypatch.setenv(LINKER_EXTRACT_CACHE_ENV, str(blocker / "kept"))
    assert kept_extract("demo", "abc", _count) == (3, "ABC")
