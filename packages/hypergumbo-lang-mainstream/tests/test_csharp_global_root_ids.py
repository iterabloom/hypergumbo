# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/csharp.py
"""WI-jogih, the C# half (scheme v21): ``global::`` no longer keeps a type
apart from its unrooted spelling.

``global::`` names C#'s root namespace. Since v19 it was taken off only
before a built-in type (``global::System.String`` is ``string``), so
``F(global::App.Model m)`` and ``F(App.Model m)`` hashed apart. It is now
left out of the hash wherever the file does not shadow the path's head (a
type the file declares, or an alias it binds, of that name), the rule Rust's
leading ``::`` follows (``FileTypeNames.root_optional``). Where the head IS
shadowed, ``global::`` is what tells the two types apart and is kept.
"""

from pathlib import Path

from hypergumbo_lang_mainstream.csharp import analyze_csharp


def _ids(tmp_path: Path, text: str) -> dict[tuple[str, int], str]:
    for old in tmp_path.iterdir():
        old.unlink()
    (tmp_path / "a.cs").write_text(text)
    return {
        (s.name, s.span.start_line): s.stable_id
        for s in analyze_csharp(tmp_path).symbols if s.kind in ("method", "property", "field")
    }


_TEMPLATE = """class C {{
  void F({0}App.Model m) {{ }}
  System.Collections.Generic.List<{0}App.Model> P {{ get; }}
  {0}App.Model f;
}}
"""


def test_a_rooted_path_hashes_as_the_unrooted_one(tmp_path: Path) -> None:
    rooted = _ids(tmp_path, _TEMPLATE.format("global::"))
    plain = _ids(tmp_path, _TEMPLATE.format(""))
    assert len(rooted) == 3  # reach
    assert rooted == plain


def test_a_shadowed_head_keeps_its_root(tmp_path: Path) -> None:
    """Control: with a type ``App`` declared in the file, ``App.Model`` is
    that type's member and ``global::App.Model`` the root namespace's: two
    types, two ids."""
    shadow = "class App { public class Model { } }\n"
    rooted = _ids(tmp_path, shadow + _TEMPLATE.format("global::"))
    plain = _ids(tmp_path, shadow + _TEMPLATE.format(""))
    assert rooted[("C.F", 3)] != plain[("C.F", 3)]
