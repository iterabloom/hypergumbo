# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
"""A class ``static {}`` block labels the scope of what it declares
(WI-dokos point 3, stable-id v21).

A ``static {}`` block labelled nothing, so a ``function k`` (or a callback)
in it hashed the id of the same declaration in the class body's other
unlabelled holders. It now labels the chain ``static {}``, a label no name
can spell.

TWO IDENTICAL STATIC BLOCKS STILL TIE: a block has no name, and the stable-id
contract forbids an ordinal ("the second block"), so the same declaration in
two blocks of one class hashes one id and is told apart only by the
occurrence split. Stated, not fixed (owner ruling 2026-11-29).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.js_ts import analyze_javascript


def _ids(root: Path, name: str, text: str, local: str) -> list[str]:
    root.mkdir(parents=True)
    (root / name).write_text(text)
    found = sorted(
        (s for s in analyze_javascript(root).symbols if s.name == local),
        key=lambda s: (s.span.start_line, s.span.start_col),
    )
    assert found, [s.name for s in analyze_javascript(root).symbols]  # reach
    return [s.stable_id or "" for s in found]


def test_static_block_callback_is_apart_from_a_class_decorator_callback(tmp_path: Path) -> None:
    """A class decorator's argument is in the class's scope and labels
    nothing: its callback tied with a static block's."""
    ids = _ids(tmp_path / "r", "a.ts", (
        "@D([1].forEach(x => x))\nclass A {\n  static { [1].forEach(x => x) }\n}\n"
    ), "_cb_forEach")
    assert len(ids) == 2 and len(set(ids)) == 2


@pytest.mark.parametrize("name", ["a.js", "a.ts"])
def test_static_block_local_is_apart_from_a_heritage_callback(tmp_path: Path, name: str) -> None:
    """An ``extends`` expression labels nothing either."""
    ids = _ids(tmp_path / "r", name, (
        "class A extends M([1].forEach(x => x)) {\n  static { [1].forEach(x => x) }\n}\n"
    ), "_cb_forEach")
    assert len(ids) == 2 and len(set(ids)) == 2


@pytest.mark.parametrize("name", ["a.js", "a.ts"])
def test_static_block_function_is_apart_from_a_method_local(tmp_path: Path, name: str) -> None:
    ids = _ids(tmp_path / "r", name, (
        "class A {\n  static { function k() {} }\n  static() { function k() {} }\n}\n"
    ), "k")
    assert len(ids) == 2 and len(set(ids)) == 2


@pytest.mark.parametrize("name", ["a.js", "a.ts"])
def test_two_identical_static_blocks_still_tie(tmp_path: Path, name: str) -> None:
    """The stated limit: no name, no ordinal, one id before the split."""
    ids = _ids(tmp_path / "r", name, (
        "class A {\n  static { function k() {} }\n  static { function k() {} }\n}\n"
    ), "k")
    assert len(ids) == 2 and ids[0] == ids[1]
