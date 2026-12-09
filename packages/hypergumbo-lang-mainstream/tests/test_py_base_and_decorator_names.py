# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
"""A class's ``base_classes`` names only bases, and a decorator is named
whole (WI-bosor).

Both were written by ``_format_annotation`` with its default
``fill_holes=False``, which writes ``""`` for an expression it has no case
for:

* a base class written as a call (``class P(namedtuple("P", "x y"))``) read
  ``base_classes == [""]``: a base named nothing. A base whose head is not a
  dotted name names no class, so it is left out of the list (no ``extends``
  edge was ever emitted for it, WI-pusan); a hole inside a named base's
  subscript is written as the source writes it;
* a decorator whose head is not a plain dotted name (``@a().b``) was named
  by its tail, ``.b``; it is named by its whole head, ``a().b``.

Neither is a stable-id input: decorator names are hashed through
``_extract_py_decorator_names`` and no base is hashed, so the ids the last
test reads do not move.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.py import _extract_py_decorator_names, analyze_python


def _symbols(tmp_path: Path, source: str) -> dict:
    (tmp_path / "m.py").write_text(source)
    return {s.name: s for s in analyze_python(tmp_path).symbols}


def test_a_call_expression_base_is_not_a_base_name(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "from collections import namedtuple\n"
        "import collections\n\n"
        "class P(namedtuple('P', 'x y')):\n    def m(self): pass\n\n"
        "class D(collections.namedtuple('D', 'a'), Exception):\n    pass\n\n"
        "class S(*bases):\n    pass\n\n"
        "class A(make().Inner):\n    pass\n\n"
        "class Q(Base):\n    def m(self): pass\n"
    ))
    assert {"P", "D", "S", "A", "Q", "P.m", "Q.m"} <= set(syms)
    assert "base_classes" not in (syms["P"].meta or {})
    assert "parent_base_classes" not in (syms["P.m"].meta or {})
    assert syms["D"].meta["base_classes"] == ["Exception"]
    assert "base_classes" not in (syms["S"].meta or {})
    assert "base_classes" not in (syms["A"].meta or {})
    # control: a named base is kept, and its methods carry it
    assert syms["Q"].meta["base_classes"] == ["Base"]
    assert syms["Q.m"].meta["parent_base_classes"] == ["Base"]


def test_a_named_base_is_written_whole(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "from typing import Callable, Generic, Literal, TypeVar\n"
        "T = TypeVar('T')\n\n"
        "class G(Generic[Callable[[int], None]]):\n    pass\n\n"
        "class L(Base[Literal[-1]]):\n    pass\n\n"
        "class H(Generic[T], pkg.mod.Base):\n    pass\n"
    ))
    assert syms["G"].meta["base_classes"] == ["Generic[Callable[[int], None]]"]
    assert syms["L"].meta["base_classes"] == ["Base[Literal[-1]]"]
    # control: a base the renderer always wrote is unchanged
    assert syms["H"].meta["base_classes"] == ["Generic[T]", "pkg.mod.Base"]


def test_a_decorator_is_named_by_its_whole_head(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "import functools\n\n"
        "@a().b\ndef f(): pass\n\n"
        "@a().wraps(1, key=2)\ndef g(): pass\n\n"
        "@registry[0]\ndef s(): pass\n\n"
        "@factory()()\ndef c(): pass\n\n"
        "@functools.lru_cache(maxsize=1)\ndef h(): pass\n\n"
        "@staticmethod\ndef k(): pass\n"
    ))

    def names(sym: str) -> list[object]:
        return [d["name"] for d in syms[sym].meta["decorators"]]

    assert names("f") == ["a().b"]
    assert names("g") == ["a().wraps"]
    assert syms["g"].meta["decorators"][0]["args"] == [1]
    assert syms["g"].meta["decorators"][0]["kwargs"] == {"key": 2}
    assert names("s") == ["registry[0]"]
    assert names("c") == ["factory()"]
    # control: plain and dotted names are as before
    assert names("h") == ["functools.lru_cache"]
    assert names("k") == ["staticmethod"]


def test_the_hashed_decorator_names_are_not_these(tmp_path: Path) -> None:
    """The stable id hashes its own decorator text (tails, arguments
    stripped); the displayed name is not read by it."""
    import ast

    tree = ast.parse("@a().b\n@functools.lru_cache(maxsize=1)\ndef f(): pass\n")
    fn = tree.body[0]
    assert isinstance(fn, ast.FunctionDef)
    assert _extract_py_decorator_names(fn) == "b,lru_cache"
