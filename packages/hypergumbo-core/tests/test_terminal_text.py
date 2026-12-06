# SPDX-License-Identifier: AGPL-3.0-or-later
"""Text the analysed repository wrote reaches the terminal shown, not obeyed.

``terminal_text.visible`` escapes control and bidirectional formatting
characters; ``hypergumbo jank`` sends git's error and every line of its text
report through it. The end-to-end test commits a file whose name holds an
escape sequence and a carriage return, which ``git log -z`` hands back as
raw bytes.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/terminal_text.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/jank/report.py
from __future__ import annotations

import pytest

from hypergumbo_core.terminal_text import visible


@pytest.mark.parametrize(("raw", "shown"), [
    ("plain path/a.py", "plain path/a.py"),
    ("a\x1b[2Kb", "a\\x1b[2Kb"),
    ("a\rb\nc\td", "a\\x0db\\x0ac\\x09d"),
    ("del\x7f c1\x9b", "del\\x7f c1\\x9b"),
    ("evil‮gnp.py", "evil\\u202egnp.py"),
    ("isolate⁦x⁩", "isolate\\u2066x\\u2069"),
    ("café 中 back\\slash", "café 中 back\\slash"),
])
def test_visible(raw: str, shown: str) -> None:
    assert visible(raw) == shown
    assert visible(shown) == shown  # once visible, it stays as it is


def test_newlines_kept_only_when_asked() -> None:
    assert visible("one\n\x1btwo", keep_newlines=True) == "one\n\\x1btwo"
    assert visible("one\n\x1btwo") == "one\\x0a\\x1btwo"


def test_jank_report_shows_a_path_holding_an_escape(git_repo, monkeypatch, capsys,
                                                   tmp_path) -> None:
    from hypergumbo_core.cli import main

    name = "src/a\x1b]0;owned\x07\rb.py"
    for i in range(4):
        git_repo.lines(name, 250 + 10 * i, tag=f"v{i}")
        git_repo.commit(f"c{i}")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    assert main(["jank", str(git_repo.root)]) == 0
    out = capsys.readouterr().out
    assert "src/a\\x1b]0;owned\\x07\\x0db.py" in out
    assert "\x1b" not in out and "\r" not in out and "\x07" not in out
