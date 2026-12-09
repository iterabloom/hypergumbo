# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/csharp.py
"""WI-lusof (scheme v21 half): an explicit interface implementation hashes
its interface; a tuple element's name is no stable-id input.

- ``void IA.F()`` and ``void IB.F()`` in one class were both minted as
  ``C.F`` and tied (split by occurrence order only). The interface they
  implement, written through the file's names, now leads the hashed name
  (``IA.F``), for every member that can name one: a method, a property, an
  indexer, an event, an operator. The displayed name stays ``C.F``.
- ``(int a, int b)`` and ``(int x, int y)`` are one type to C# (CS0111: no
  overload on element names), but the names were hashed, so renaming one
  moved the id. A tuple type is hashed without its element names wherever
  C# hashes a type: a parameter, a return, a property, a field, a tuple
  nested in a type argument or another tuple.

Tests run ``analyze_csharp`` (before the occurrence split).
"""

from pathlib import Path

from hypergumbo_lang_mainstream.csharp import analyze_csharp


def _ids(tmp_path: Path, text: str) -> dict[tuple[str, str, int], str]:
    """(kind, name, start line) -> stable id, for one file ``a.cs``."""
    for old in tmp_path.iterdir():
        old.unlink()
    (tmp_path / "a.cs").write_text(text)
    return {
        (s.kind, s.name, s.span.start_line): s.stable_id
        for s in analyze_csharp(tmp_path).symbols if s.kind != "file"
    }


_EXPLICIT = """interface IA { void F(); int P { get; } int this[int i] { get; } event System.EventHandler E; }
interface IB { void F(); int P { get; } int this[int i] { get; } event System.EventHandler E; }
class C : IA, IB {
  void IA.F() { }
  void IB.F() { }
  int IA.P => 0;
  int IB.P => 0;
  int IA.this[int i] => 0;
  int IB.this[int i] => 0;
  event System.EventHandler IA.E { add {} remove {} }
  event System.EventHandler IB.E { add {} remove {} }
}
"""


def test_explicit_interface_implementations_do_not_tie(tmp_path: Path) -> None:
    ids = _ids(tmp_path, _EXPLICIT)
    for kind, name, lines in (
        ("method", "C.F", (4, 5)), ("property", "C.P", (6, 7)),
        ("subscript", "C.this[]", (8, 9)), ("event", "C.E", (10, 11)),
    ):
        first, second = (ids[(kind, name, line)] for line in lines)
        assert first != second, (kind, name)


def test_the_interface_is_hashed_through_the_files_names(tmp_path: Path) -> None:
    """``IList<System.Int32>.Add`` and ``IList<int>.Add`` implement one
    interface member: one id (control: an implicit implementation keeps the
    value it had, which no interface spells)."""
    template = (
        "class C : System.Collections.Generic.IList<int> {{\n"
        "  void {}.Add(int x) {{ }}\n"
        "  void Add(int x, int y) {{ }}\n"
        "}}\n"
    )
    one = _ids(tmp_path, template.format("System.Collections.Generic.IList<int>"))
    other = _ids(tmp_path, template.format("System.Collections.Generic.IList<System.Int32>"))
    assert one == other
    assert one[("method", "C.Add", 2)] != one[("method", "C.Add", 3)]  # reach


def test_tuple_element_names_are_not_hashed(tmp_path: Path) -> None:
    template = (
        "class Q {{\n"
        "  int T(({0}) t) {{ return 0; }}\n"
        "  ({0}) R() {{ return default; }}\n"
        "  System.Collections.Generic.List<({0})> Xs {{ get; }}\n"
        "  ({0}) f;\n"
        "  (int n, ({0}) m) Nested() {{ return default; }}\n"
        "}}\n"
    )
    named = _ids(tmp_path, template.format("int a, int b"))
    renamed = _ids(tmp_path, template.format("int x, int y"))
    bare = _ids(tmp_path, template.format("int, int"))
    assert named == renamed == bare
    assert len(named) == 6  # reach: the class and five members


def test_tuple_element_types_still_count(tmp_path: Path) -> None:
    """Control: a tuple of other element types is another type."""
    one = _ids(tmp_path, "class Q { int T((int a, int b) t) { return 0; } }\n")
    other = _ids(tmp_path, "class Q { int T((int a, long b) t) { return 0; } }\n")
    assert one[("method", "Q.T", 1)] != other[("method", "Q.T", 1)]


def test_locals_of_two_explicit_implementations_do_not_tie(tmp_path: Path) -> None:
    ids = _ids(tmp_path, (
        "class C : IA, IB {\n"
        "  void IA.F() { void H() { } }\n"
        "  void IB.F() { void H() { } }\n"
        "}\n"
    ))
    assert ids[("function", "C.F.H", 2)] != ids[("function", "C.F.H", 3)]
