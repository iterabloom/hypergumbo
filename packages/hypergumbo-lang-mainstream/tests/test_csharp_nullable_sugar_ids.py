# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/csharp.py
"""WI-zagon part 2 for C# (owner decision C5, scheme v21): ``int?`` is the
canonical spelling of a nullable value type.

``int?``, ``Nullable<int>`` (under ``using System;``) and
``System.Nullable<int>`` are one type, but hashed three ways
(028ab7dc33d13f28 / b21a22b3bb6f932c / 098b5ed74dc34244 on the packet
reader's fixture). The long forms are now hashed as the sugar ``T?``, at any
depth and in every place C# hashes a type; ``int?`` hashes as it did.
A bare ``Nullable<...>`` is ``System.Nullable`` only under ``using System;``
in a file that neither declares nor aliases a ``Nullable`` of its own.
"""

from pathlib import Path

from hypergumbo_lang_mainstream.csharp import analyze_csharp


def _ids(tmp_path: Path, text: str) -> dict[tuple[str, int], str]:
    for old in tmp_path.iterdir():
        old.unlink()
    (tmp_path / "a.cs").write_text(text)
    return {
        (s.name, s.span.start_line): s.stable_id
        for s in analyze_csharp(tmp_path).symbols if s.kind != "file"
    }


_TEMPLATE = """using System;
class C {{
  void F({0} x) {{ }}
  {0} R() {{ return null; }}
  System.Collections.Generic.List<{0}> P {{ get; }}
  {0} f;
}}
"""


def test_the_long_forms_hash_as_the_sugar(tmp_path: Path) -> None:
    sugar = _ids(tmp_path, _TEMPLATE.format("int?"))
    bare = _ids(tmp_path, _TEMPLATE.format("Nullable<int>"))
    qualified = _ids(tmp_path, _TEMPLATE.format("System.Nullable<System.Int32>"))
    rooted = _ids(tmp_path, _TEMPLATE.format("global::System.Nullable<int>"))
    assert len(sugar) == 5  # reach: the class and four members
    assert sugar == bare == qualified == rooted


def test_the_sugar_keeps_its_value(tmp_path: Path) -> None:
    """Control: ``int?`` hashes what scheme v20 gave it (the packet reader's
    value for ``void F(int? x)`` in ``class C``, computed on the base
    commit)."""
    ids = _ids(tmp_path, "using System;\nclass C { void F(int? x) { } }\n")
    assert ids[("C.F", 2)].split(":", 1)[1] == "028ab7dc33d13f28"


def test_a_nullable_of_the_files_own_is_not_folded(tmp_path: Path) -> None:
    """Control: a ``Nullable<T>`` the file declares, or ``Nullable`` with no
    ``using System;``, is not ``System.Nullable``."""
    own = "using System;\nclass Nullable<T> { }\nclass C {\n  void F(Nullable<int> x) { }\n}\n"
    sugar = "using System;\nclass Nullable<T> { }\nclass C {\n  void F(int? x) { }\n}\n"
    assert _ids(tmp_path, own)[("C.F", 4)] != _ids(tmp_path, sugar)[("C.F", 4)]
    unimported = _ids(tmp_path, "class C {\n  void F(Nullable<int> x) { }\n}\n")
    imported = _ids(tmp_path, "class C {\n  void F(int? x) { }\n}\n")
    assert unimported[("C.F", 2)] != imported[("C.F", 2)]


def test_an_unclosed_long_form_is_left_as_written() -> None:
    """A text cut off inside its type arguments (a parse error) is not
    rewritten."""
    from hypergumbo_lang_mainstream.csharp import _csharp_nullable_sugar

    assert _csharp_nullable_sugar("System.Nullable<int") == "System.Nullable<int"
    assert _csharp_nullable_sugar("List<System.Nullable<(int, int)>>") == "List<(int, int)?>"
