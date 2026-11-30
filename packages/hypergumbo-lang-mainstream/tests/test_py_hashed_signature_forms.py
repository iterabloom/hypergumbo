# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
"""What a ``def``'s hashed signature writes (WI-gikif).

The typed stable id of a ``def`` hashes its normalized signature
(``_python_callable_hashed``). Three forms of the declaration were left out
of that text, so declarations that differ in them shared one id:

* the ``/`` (positional-only) and bare ``*`` (keyword-only) markers:
  ``f(a, /, b)``, ``f(a, *, b)`` and ``f(a, b)`` are three callables;
* the annotation of ``*args`` / ``**kwargs``: written as ``*<type>`` and
  ``**<type>``, names dropped as for every typed parameter (an unannotated
  one keeps its name, as an unannotated parameter does);
* the PEP 695 type-parameter clause (``def f[T: int](x: T)``): written in
  front, each type parameter as its position (``[$0: int]($0)``), as Kotlin
  hashes ``fun <T : Number>``, so renaming ``T`` moves no id.

Each test has a control: the form written the other way, or a declaration
without the form, whose hashed text is the one it had.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.py import _python_callable_hashed, analyze_python


def _hashed(source: str) -> str | None:
    fn = ast.parse(source).body[-1]
    assert isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
    return _python_callable_hashed(fn)[0]


def _ids(tmp_path: Path, *defs: str) -> list[str]:
    """The stable id of ``f`` in each source, one directory each, one path."""
    out = []
    for i, source in enumerate(defs):
        d = tmp_path / f"d{i}"
        d.mkdir()
        (d / "m.py").write_text(source)
        [f] = [s for s in analyze_python(d).symbols if s.name == "f"]
        out.append(f.stable_id)
    return out


def test_the_markers_are_hashed(tmp_path: Path) -> None:
    assert _hashed("def f(a, /, b): pass") == "(a,/,b)"
    assert _hashed("def f(a, *, b): pass") == "(a,*,b)"
    assert _hashed("def f(a: int, /, *, b: str): pass") == "(int,/,*,str)"
    # control: ``*args`` is the keyword-only marker itself, no second one
    assert _hashed("def f(a, *args, b): pass") == "(a,*args,b)"
    assert _hashed("def f(a, b): pass") == "(a,b)"
    ids = _ids(tmp_path, "def f(a, /, b): pass\n", "def f(a, *, b): pass\n",
               "def f(a, b): pass\n")
    assert len(set(ids)) == 3


def test_varargs_annotations_are_hashed(tmp_path: Path) -> None:
    assert _hashed("def f(*args: int, **kw: str): pass") == "(*int,**str)"
    assert _hashed("def f(x: int, *a: list[int], k: str, **kw: object) -> None: pass") == (
        "(int,*list[int],str,**object)None")
    # control: unannotated ones keep their names, as before
    assert _hashed("def f(*args, **kw): pass") == "(*args,**kw)"
    ids = _ids(tmp_path, "def f(*args: int, **kw: str): pass\n",
               "def f(*args: str, **kw: int): pass\n",
               "def f(*xs: int, **ks: str): pass\n")
    assert ids[0] != ids[1]
    # renaming an annotated ``*args`` moves no id
    assert ids[0] == ids[2]


_PEP695 = sys.version_info >= (3, 12)


def _needs_312(source: str) -> None:
    """PEP 695 is Python 3.12 syntax; hypergumbo supports 3.10, whose parser
    refuses it: asserted, then skipped (as test_py_annotation_rendering does
    for 3.11 syntax)."""
    if not _PEP695:
        with pytest.raises(SyntaxError):
            ast.parse(source)
        pytest.skip("PEP 695 syntax needs Python 3.12")


def test_type_parameters_are_hashed(tmp_path: Path) -> None:
    src = "def f[T: int, *Ts, **P](x: T, *a: *Ts) -> T: pass"
    _needs_312(src)
    assert _hashed("def f[T](x: T) -> T: pass") == "[$0]($0)$0"
    assert _hashed("def f[T: int](x: T) -> T: pass") == "[$0: int]($0)$0"
    assert _hashed("def f[T: (int, str)](x): pass") == "[$0: (int, str)](x)"
    assert _hashed("def f[K, V](m: dict[K, V]) -> V: pass") == "[$0, $1](dict[$0, $1])$1"
    assert _hashed("def f[*Ts, **P](): pass") == "[*$0, **$1]()"
    # control: a def without a clause hashes what it did
    assert _hashed("def f(x: T) -> T: pass") == "(T)T"
    ids = _ids(tmp_path, "def f[T](x): pass\n", "def f[T: int](x): pass\n",
               "def f(x): pass\n", "def f[U](x): pass\n")
    assert len(set(ids[:3])) == 3
    # renaming a type parameter moves no id
    assert ids[0] == ids[3]
