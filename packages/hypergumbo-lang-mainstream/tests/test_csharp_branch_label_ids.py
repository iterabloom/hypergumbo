# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/csharp.py
"""WI-zisam (owner decision C2, scheme v21): a C# declaration's open ``#if``
/ ``#elif`` / ``#else`` branches are in its stable id's chain, as C's and
C++'s are (``analyze.c_family.c_family_open_guards``, WI-sifar).

``int Run(int x)`` under ``#if FAST`` and again under ``#else`` tied (one
pre-split id, split by occurrence order only). Each branch is named by its
conditional's head and, after the first, its own (``#if FAST``, ``#if FAST
#else``), at the level it opens in, as written (not evaluated). A
declaration in no branch keeps its value.
"""

from pathlib import Path

from hypergumbo_lang_mainstream.csharp import analyze_csharp


def _ids(tmp_path: Path, text: str) -> dict[tuple[str, str, int], str]:
    for old in tmp_path.iterdir():
        old.unlink()
    (tmp_path / "a.cs").write_text(text)
    return {
        (s.kind, s.name, s.span.start_line): s.stable_id
        for s in analyze_csharp(tmp_path).symbols if s.kind != "file"
    }


_ALTERNATIVES = """class K {
#if FAST
  int Run(int x) { return x; }
  int f;
#elif SLOW
  int Run(int x) { return x * 2; }
  int f;
#else
  int Run(int x) { return -x; }
  int f;
#endif
  int Plain() { return 0; }
}
#if WIN
class W { }
#else
class W { }
#endif
"""


def test_alternatives_in_branches_do_not_tie(tmp_path: Path) -> None:
    ids = _ids(tmp_path, _ALTERNATIVES)
    runs = {ids[("method", "K.Run", line)] for line in (3, 6, 9)}
    fields = {ids[("field", "K.f", line)] for line in (4, 7, 10)}
    types = {ids[("class", "W", line)] for line in (15, 17)}
    assert len(runs) == 3 and len(fields) == 3 and len(types) == 2


def test_a_declaration_in_no_branch_keeps_its_value(tmp_path: Path) -> None:
    """Control: ``Plain`` and ``K`` hash what they hash without any
    conditional in the file."""
    guarded = _ids(tmp_path, _ALTERNATIVES)
    plain = _ids(tmp_path, "class K {\n  int Plain() { return 0; }\n}\n")
    assert guarded[("method", "K.Plain", 12)] == plain[("method", "K.Plain", 2)]
    assert guarded[("class", "K", 1)] == plain[("class", "K", 1)]


def test_a_branch_label_is_layout_free(tmp_path: Path) -> None:
    one = _ids(tmp_path, "class K {\n#if A && B\n  void F() { }\n#endif\n}\n")
    other = _ids(tmp_path, "class K {\n#if A&&B\n  void F() { }\n#endif\n}\n")
    assert one[("method", "K.F", 3)] == other[("method", "K.F", 3)]


def test_a_guarded_local_function_hashes_its_branch(tmp_path: Path) -> None:
    ids = _ids(tmp_path, (
        "class K {\n"
        "  void M() {\n"
        "#if A\n"
        "    void H() { }\n"
        "#else\n"
        "    void H() { }\n"
        "#endif\n"
        "  }\n"
        "}\n"
    ))
    assert ids[("function", "K.M.H", 4)] != ids[("function", "K.M.H", 6)]
