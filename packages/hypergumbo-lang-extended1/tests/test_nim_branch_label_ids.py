# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/nim.py
"""WI-zisam (owner decision C2, scheme v21): a Nim declaration's open
``when`` branches are in its stable id's chain, as C's and C++'s ``#if``
branches are (WI-sifar).

``proc run(x: int): int`` under ``when defined(windows):`` and again under
its ``else:`` tied (one pre-split id). Each branch is named as the C
family's are: ``when defined(windows)``, ``when A elif B``, ``when A else``,
the conditions as written in one spacing. An object's ``when`` field
variants are labelled the same way. A declaration in no branch keeps its
value.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_extended1.nim import analyze_nim


def _ids(tmp_path: Path, text: str) -> dict[tuple[str, int], str]:
    for old in tmp_path.iterdir():
        old.unlink()
    (tmp_path / "a.nim").write_text(text)
    return {(s.name, s.span.start_line): s.stable_id for s in analyze_nim(tmp_path).symbols}


_BRANCHES = """when defined(windows):
  proc run(x: int): int = x
elif defined(linux):
  proc run(x: int): int = -x
else:
  proc run(x: int): int = 0
type T = object
  when defined(fast):
    x: int
  else:
    x: int
proc plain(x: int): int = x
"""


def test_alternatives_in_branches_do_not_tie(tmp_path: Path) -> None:
    ids = _ids(tmp_path, _BRANCHES)
    assert len({ids[("run", line)] for line in (2, 4, 6)}) == 3
    assert ids[("T.x", 9)] != ids[("T.x", 11)]


def test_a_declaration_in_no_branch_keeps_its_value(tmp_path: Path) -> None:
    guarded = _ids(tmp_path, _BRANCHES)
    plain = _ids(tmp_path, "proc plain(x: int): int = x\n")
    assert guarded[("plain", 12)] == plain[("plain", 1)]


def test_a_condition_is_hashed_in_one_spacing(tmp_path: Path) -> None:
    one = _ids(tmp_path, "when defined(windows):\n  proc run(): int = 1\n")
    other = _ids(tmp_path, "when defined( windows ):\n  proc run(): int = 1\n")
    assert one == other
