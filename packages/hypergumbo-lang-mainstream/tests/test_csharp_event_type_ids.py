# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/csharp.py
"""WI-ruros (scheme v21): an event's delegate type is hashed as a field's
and a property's type is: through the file's ``using`` aliases and the
keyword-type table, its tuple element names left out.

``event H E1 { add {} remove {} }`` under ``using H = System.EventHandler;``
and ``event System.EventHandler E1 { ... }`` hashed apart, and so did
``System.Action<string>`` and ``System.Action<System.String>``, while the
same pair as fields shared one id. Both event forms (with accessors, and
field-like) now take the field's path.
"""

from pathlib import Path

from hypergumbo_lang_mainstream.csharp import analyze_csharp


def _events(tmp_path: Path, text: str) -> dict[str, str]:
    for old in tmp_path.iterdir():
        old.unlink()
    (tmp_path / "a.cs").write_text(text)
    return {
        s.name: s.stable_id for s in analyze_csharp(tmp_path).symbols
        if s.kind in ("event", "field")
    }


_ALIASED = """using H = System.EventHandler;
class A {
  event H E1 { add {} remove {} }
  H F1;
  event System.Action<string> E2 { add {} remove {} }
  event H E3;
}
"""

_WRITTEN = """
class A {
  event System.EventHandler E1 { add {} remove {} }
  System.EventHandler F1;
  event System.Action<System.String> E2 { add {} remove {} }
  event System.EventHandler E3;
}
"""


def test_an_event_type_is_hashed_through_the_files_names(tmp_path: Path) -> None:
    aliased = _events(tmp_path, _ALIASED)
    written = _events(tmp_path, _WRITTEN)
    assert set(aliased) == {"A.E1", "A.F1", "A.E2", "A.E3"}  # reach
    assert aliased == written


def test_an_unaliased_event_type_keeps_its_value(tmp_path: Path) -> None:
    """Control: under ``using System;`` a bare ``EventHandler`` is written
    as it is (only the built-in types' framework names are bound), so the
    event keeps the value scheme v20 gave it (digest computed on the base
    commit)."""
    ids = _events(tmp_path, (
        "using System;\nclass A {\n  event EventHandler E1 { add {} remove {} }\n}\n"
    ))
    assert ids["A.E1"].split(":", 1)[1] == "1b49ad11bb9a395c"


def test_an_event_tuple_type_drops_element_names(tmp_path: Path) -> None:
    one = _events(tmp_path, "class A { event System.Action<(int a, int b)> E; }\n")
    other = _events(tmp_path, "class A { event System.Action<(int x, int y)> E; }\n")
    assert one == other and "A.E" in one
