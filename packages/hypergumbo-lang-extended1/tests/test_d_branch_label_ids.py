# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/d_lang.py
"""WI-zisam (owner decision C2, scheme v21): a D declaration's open
``version`` / ``static if`` / ``debug`` branches are in its stable id's
chain, as C's and C++'s ``#if`` branches are (WI-sifar).

``int run(int x)`` under ``version (Windows) { }`` and again under its
``else`` tied (one pre-split id). Each branch is named as the C family's
are: by its condition as written (``version (Windows)``, ``static if
(true)``, ``debug``), and an ``else`` part by its condition and ``else``; a
chain of ``else version (B)`` nests. A declaration in no branch keeps its
value.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_extended1.d_lang import analyze_d


def _ids(tmp_path: Path, text: str) -> dict[tuple[str, int], str]:
    for old in tmp_path.iterdir():
        old.unlink()
    (tmp_path / "a.d").write_text(text)
    return {(s.name, s.span.start_line): s.stable_id for s in analyze_d(tmp_path).symbols}


_BRANCHES = """module a;
version (Windows) {
  int run(int x) { return x; }
} else version (linux) {
  int run(int x) { return -x; }
} else {
  int run(int x) { return 0; }
}
static if (true) {
  int w(int x) { return x; }
} else {
  int w(int x) { return -x; }
}
struct S {
  debug void f() {}
  debug { } else void f() {}
}
int plain(int x) { return x; }
"""


def test_alternatives_in_branches_do_not_tie(tmp_path: Path) -> None:
    ids = _ids(tmp_path, _BRANCHES)
    assert len({ids[("run", line)] for line in (3, 5, 7)}) == 3
    assert ids[("w", 10)] != ids[("w", 12)]
    assert ids[("S.f", 15)] != ids[("S.f", 16)]


def test_a_declaration_in_no_branch_keeps_its_value(tmp_path: Path) -> None:
    guarded = _ids(tmp_path, _BRANCHES)
    plain = _ids(tmp_path, "module a;\nint plain(int x) { return x; }\n")
    assert guarded[("plain", 18)] == plain[("plain", 2)]


def test_a_condition_is_hashed_in_one_spacing(tmp_path: Path) -> None:
    one = _ids(tmp_path, "version (Windows) {\n  int run() { return 1; }\n}\n")
    other = _ids(tmp_path, "version(  Windows ) {\n  int run() { return 1; }\n}\n")
    assert one == other
