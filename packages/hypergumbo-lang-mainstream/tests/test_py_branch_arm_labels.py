# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
"""A branch arm is a scope label of a Python stable id (decision C1, WI-vijov).

Two ``def f`` in the arms of one ``try`` / ``except`` (or ``if`` / ``else``)
had the same name, the same scope and no holder between them: one stable id,
split only by occurrence order. Each arm is now a label of the identity
chain, by its KEYWORD only (``if``, ``else``, ``try``, ``except``,
``finally``): never the condition or the exception type, never an ordinal.
Two arms of one keyword in one scope (two ``if`` statements) still tie, as
the ruling accepts. A ``with`` or a loop is no branch and labels nothing.
The ``qualified_name`` field and the name registry are unchanged.

``analyze_python`` returns the ids before the occurrence split, so a tie is
two equal ids here.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.py import analyze_python


def _syms(tmp_path: Path, name: str, source: str) -> list:
    d = tmp_path / name
    d.mkdir()
    (d / "m.py").write_text(source)
    return analyze_python(d).symbols


def _ids(syms: list, name: str) -> list[str]:
    return [s.stable_id for s in syms if s.name == name]


def test_the_arms_of_one_try_or_if_do_not_tie(tmp_path: Path) -> None:
    syms = _syms(tmp_path, "a", (
        "import sys\n"
        "try:\n    def f(): pass\nexcept ImportError:\n    def f(): pass\n"
        "else:\n    def f(): pass\nfinally:\n    def f(): pass\n"
        "if sys.platform:\n    def g(): pass\n"
        "elif sys.byteorder:\n    def g(): pass\n"
        "else:\n    def g(): pass\n"
        "try:\n    class K: pass\nexcept ImportError:\n    class K: pass\n"
        "def outer():\n"
        "    if sys.platform:\n        def h(): pass\n"
        "    else:\n        def h(): pass\n"
        "class C:\n"
        "    if sys.platform:\n        def m(self): pass\n"
        "    else:\n        def m(self): pass\n"
    ))
    for name, count in (("f", 4), ("g", 3), ("K", 2), ("outer.h", 2), ("C.m", 2)):
        ids = _ids(syms, name)
        assert len(ids) == count, name
        assert len(set(ids)) == count, name
    # the field the registry reads is unchanged
    assert {s.qualified_name for s in syms if s.name == "C.m"} == {"C.m"}
    assert {s.qualified_name for s in syms if s.name == "outer.h"} == {"outer.h"}


def test_the_label_is_the_keyword_only(tmp_path: Path) -> None:
    a = _syms(tmp_path, "a", "if A:\n    def f(): pass\n")
    b = _syms(tmp_path, "b", "if B and C:\n    def f(): pass\n")
    c = _syms(tmp_path, "c", "try:\n    pass\nexcept ValueError:\n    def f(): pass\n")
    d = _syms(tmp_path, "d", "try:\n    pass\nexcept (KeyError, OSError) as e:\n    def f(): pass\n")
    assert _ids(a, "f") == _ids(b, "f")
    assert _ids(c, "f") == _ids(d, "f")
    assert _ids(a, "f") != _ids(c, "f")
    top = _syms(tmp_path, "t", "def f(): pass\n")
    assert _ids(top, "f") not in (_ids(a, "f"), _ids(c, "f"))
    # two arms of one keyword in one scope still tie (accepted by the ruling)
    twin = _syms(tmp_path, "e", "if A:\n    def f(): pass\nif B:\n    def f(): pass\n")
    ids = _ids(twin, "f")
    assert len(ids) == 2 and ids[0] == ids[1]


def test_no_branch_no_label(tmp_path: Path) -> None:
    """Control: a ``with`` or a loop is no arm, and a def outside any arm
    hashes what it did (the same id as written at the top level)."""
    top = _syms(tmp_path, "a", "def f(x: int): pass\nclass C:\n    def m(self): pass\n")
    held = _syms(tmp_path, "b", (
        "with open('x'):\n    def f(x: int): pass\n"
        "class C:\n    for _ in ():\n        def m(self): pass\n"
    ))
    branch = _syms(tmp_path, "c", "if True:\n    def f(x: int): pass\n")
    assert _ids(top, "f") == _ids(held, "f")
    assert _ids(top, "C.m") == _ids(held, "C.m")
    assert _ids(top, "f") != _ids(branch, "f")


def test_a_call_still_reaches_a_def_in_an_arm(tmp_path: Path) -> None:
    d = tmp_path / "a"
    d.mkdir()
    (d / "m.py").write_text(
        "try:\n    from fast import f\nexcept ImportError:\n    def f(): pass\n"
        "def g():\n    f()\n"
    )
    result = analyze_python(d)
    ids = {s.name: s.id for s in result.symbols if s.name in ("f", "g")}
    assert len(ids) == 2
    assert any(e.src == ids["g"] and e.dst == ids["f"] for e in result.edges
               if e.edge_type == "calls")
