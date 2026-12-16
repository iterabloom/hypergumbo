# SPDX-License-Identifier: AGPL-3.0-or-later
"""Masked source text is kept across runs by the text it came from (ADR-0068).

``HYPERGUMBO_MASKED_TEXT_CACHE`` names a directory. Masking is a function of
the file's text, its language and whether string literals are blanked too, so
``read_masked_source`` keeps each masked text under those inputs (and the
analyzer identity) and a later run reads it back instead of parsing the file
with tree-sitter and walking the tree again.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.linkers import _text_filters
from hypergumbo_core.linkers._text_filters import (
    MASKED_TEXT_CACHE_ENV,
    mask_doc_regions,
    read_masked_source,
)

SOURCE = '"""Module doc."""\n# a comment\nx = "literal"\n'


def _forbid_masking(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("masked again instead of read back")

    monkeypatch.setattr(_text_filters, "mask_doc_regions", refuse)


def _entries(cache: Path) -> list[Path]:
    return sorted(p for p in cache.rglob("*") if p.is_file())


@pytest.fixture()
def kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache = tmp_path / "kept"
    monkeypatch.setenv(MASKED_TEXT_CACHE_ENV, str(cache))
    return cache


def test_unchanged_text_is_read_back(
    tmp_path: Path, kept: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "a.py"
    src.write_text(SOURCE)
    first = read_masked_source(src)
    assert first == mask_doc_regions(SOURCE, "python")
    assert "comment" not in first
    assert len(_entries(kept)) == 1
    _forbid_masking(monkeypatch)
    assert read_masked_source(src) == first


def test_edited_text_is_masked_again(tmp_path: Path, kept: Path) -> None:
    src = tmp_path / "a.py"
    src.write_text(SOURCE)
    read_masked_source(src)
    edited = SOURCE.replace("a comment", "another") + "y = 2  # tail\n"
    src.write_text(edited)
    assert read_masked_source(src) == mask_doc_regions(edited, "python")
    assert len(_entries(kept)) == 2


def test_literal_masking_is_kept_apart(tmp_path: Path, kept: Path) -> None:
    src = tmp_path / "a.py"
    src.write_text(SOURCE)
    plain = read_masked_source(src)
    blanked = read_masked_source(src, mask_string_literals_too=True)
    assert "literal" in plain
    assert "literal" not in blanked
    assert blanked == mask_doc_regions(SOURCE, "python", mask_string_literals_too=True)
    assert read_masked_source(src) == plain


def test_damaged_entry_is_masked_again_and_replaced(
    tmp_path: Path, kept: Path
) -> None:
    src = tmp_path / "a.py"
    src.write_text(SOURCE)
    good = read_masked_source(src)
    [entry] = _entries(kept)
    entry.write_bytes(b"\xff\xfe not text")
    assert read_masked_source(src) == good
    assert entry.read_text(encoding="utf-8") == good


def test_without_the_variable_nothing_is_written(tmp_path: Path) -> None:
    src = tmp_path / "a.py"
    src.write_text(SOURCE)
    assert read_masked_source(src) == mask_doc_regions(SOURCE, "python")
    assert [p.name for p in tmp_path.iterdir()] == ["a.py"]


def test_unwritable_directory_still_masks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "a.py"
    src.write_text(SOURCE)
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the directory should be")
    monkeypatch.setenv(MASKED_TEXT_CACHE_ENV, str(blocker / "kept"))
    assert read_masked_source(src) == mask_doc_regions(SOURCE, "python")
