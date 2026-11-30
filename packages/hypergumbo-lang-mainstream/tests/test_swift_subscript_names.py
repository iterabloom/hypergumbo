# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""A Swift subscript is named by its argument labels, never by an internal name (WI-sorir).

``subscript(i: Int)`` takes no argument label (``s[0]``); its one name ``i`` is
internal, so the subscript is ``subscript(_:)``, as ``subscript(_ i: Int)`` is.
``subscript(key k: String)`` takes the label ``key`` (``s[key: "a"]``) and is
``subscript(key:)``. Until scheme v21 the unlabelled one was ``subscript(i:)``
and renaming ``i``, which no caller writes, moved its id and the ids of what it
declares.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
from hypergumbo_lang_mainstream.swift import analyze_swift


def _ids(tmp_path: Path, tag: str, source: str) -> dict[str, list[str | None]]:
    root = tmp_path / tag
    root.mkdir()
    (root / "a.swift").write_text(source)
    out: dict[str, list[str | None]] = {}
    for sym in analyze_swift(root).symbols:
        out.setdefault(sym.name, []).append(sym.stable_id)
    return out


def _source(internal: str) -> str:
    return (
        "struct S {\n"
        f"    subscript({internal}: Int) -> Int {{ func h() -> Int {{ 0 }}; return h() }}\n"
        "    subscript(key k: String) -> Int { 0 }\n"
        "    subscript(x: Int, key k: Int) -> Int { 0 }\n"
        "}\n"
    )


def test_an_unlabelled_subscript_is_named_by_no_label(tmp_path: Path) -> None:
    ids = _ids(tmp_path, "i", _source("i"))
    assert "S.subscript(_:)" in ids, sorted(ids)
    assert "S.subscript(i:)" not in ids
    assert "S.subscript(_:key:)" in ids, sorted(ids)


def test_renaming_the_internal_name_moves_nothing(tmp_path: Path) -> None:
    before = _ids(tmp_path, "i", _source("i"))
    after = _ids(tmp_path, "j", _source("j"))
    explicit = _ids(tmp_path, "u", _source("_ i"))
    for name in ("S.subscript(_:)", "S.h"):
        assert before[name] == after[name] == explicit[name], name


def test_a_labelled_subscript_keeps_its_name_and_id(tmp_path: Path) -> None:
    """Control: the reader's sorir1 ``subscript(key k: String)``."""
    ids = _ids(tmp_path, "k", (
        "struct S {\n"
        "    subscript(i: Int) -> Int { return i }\n"
        "    subscript(key k: String) -> Int { return 0 }\n"
        "}\n"
    ))
    assert ids["S.subscript(key:)"] == [f"{STABLE_ID_PREFIX}2a49817f758fb829"]
