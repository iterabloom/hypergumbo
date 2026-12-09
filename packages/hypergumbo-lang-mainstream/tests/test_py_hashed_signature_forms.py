# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
"""What a ``def``'s hashed signature writes (WI-gikif).

The typed stable id of a ``def`` hashes its normalized signature
(``_python_callable_hashed``). Three forms of the declaration are written
into that text; left out, declarations that differ in them would share one
id:

* the ``/`` (positional-only) and bare ``*`` (keyword-only) markers:
  ``f(a, /, b)``, ``f(a, *, b)`` and ``f(a, b)`` are three callables;
* the annotation of ``*args`` / ``**kwargs``: written as ``*<type>`` and
  ``**<type>``, names dropped as for every typed parameter (an unannotated
  one keeps its name, as an unannotated parameter does);
* the PEP 695 type-parameter clause (``def f[T: int](x: T)``): written in
  front, each type parameter as its position (``[$0: int]($0)``), as Kotlin
  hashes ``fun <T : Number>``, so renaming ``T`` moves no id.

The text is also never cut, however long the signature.

Each test has a control: the form written the other way, or a declaration
without the form, whose hashed text the form does not change.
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
    # control: unannotated ones keep their names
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
    # control: a def without a clause hashes no clause, and ``T`` keeps its name
    assert _hashed("def f(x: T) -> T: pass") == "(T)T"
    ids = _ids(tmp_path, "def f[T](x): pass\n", "def f[T: int](x): pass\n",
               "def f(x): pass\n", "def f[U](x): pass\n")
    assert len(set(ids[:3])) == 3
    # renaming a type parameter moves no id
    assert ids[0] == ids[3]


def _with_type_parameters(source: str, *params: tuple[str, str]) -> str | None:
    """The hashed text of ``source``'s ``def`` with ``type_params`` set by
    hand: each ``(name, text)`` becomes a node that carries the ``name`` and
    unparses as ``text``, the two things the reader takes from a type
    parameter. A ``Name`` node does both on every Python."""
    fn = ast.parse(source).body[-1]
    assert isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
    nodes = []
    for name, text in params:
        node = ast.Name(id=text, ctx=ast.Load())
        node.name = name  # type: ignore[attr-defined]
        nodes.append(node)
    fn.type_params = nodes  # type: ignore[attr-defined,assignment,unused-ignore]
    return _python_callable_hashed(fn)[0]


def test_type_parameters_are_read_from_the_node_on_any_python() -> None:
    """The clause is 3.12 syntax, so the test above is skipped on 3.10 and
    3.11 and the reader's lines would run on no test there. The reader takes
    ``type_params`` from the node, whoever set it: here a ``def`` every
    Python parses is given the type parameters by hand. On 3.12 the result
    is compared with the parsed clause, so the stand-in cannot drift from
    what ``ast`` writes."""
    cases = [
        ("def f(x: T) -> T: pass", [("T", "T")],
         "def f[T](x: T) -> T: pass", "[$0]($0)$0"),
        ("def f(x: T) -> T: pass", [("T", "T: int")],
         "def f[T: int](x: T) -> T: pass", "[$0: int]($0)$0"),
        ("def f(m: dict[K, V]) -> V: pass", [("K", "K"), ("V", "V")],
         "def f[K, V](m: dict[K, V]) -> V: pass", "[$0, $1](dict[$0, $1])$1"),
        ("def f(): pass", [("Ts", "*Ts"), ("P", "**P")],
         "def f[*Ts, **P](): pass", "[*$0, **$1]()"),
    ]
    for plain, params, written, expected in cases:
        assert _with_type_parameters(plain, *params) == expected
        if _PEP695:
            assert _hashed(written) == expected
    # control: an empty list is no clause, the text a def without one has
    assert _with_type_parameters("def f(x: T) -> T: pass") == "(T)T"


LONG_A = ("def f(alpha_parameter_long: int, beta_parameter_long: int, "
          "gamma_long: int) -> int: ...")
LONG_B = ("def f(alpha_parameter_long: int, beta_parameter_long: int, "
          "gamma_long: str) -> str: ...")


def test_a_long_signature_is_hashed_whole(tmp_path: Path) -> None:
    """The hashed text is never cut: a cut drops the closing paren, the
    def falls to the untyped tier (parameter count only), and two long
    ``@overload`` stubs of one function tie."""
    assert _hashed(LONG_A) == "(int,int,int)int"
    assert _hashed(LONG_B) == "(int,int,str)str"
    d = tmp_path / "o"
    d.mkdir()
    (d / "m.py").write_text(
        "from typing import overload\n\n"
        f"@overload\n{LONG_A}\n@overload\n{LONG_B}\n"
        "def f(alpha_parameter_long, beta_parameter_long, gamma_long): pass\n"
    )
    fs = [s for s in analyze_python(d).symbols if s.name == "f"]
    assert len(fs) == 3
    assert len({s.stable_id for s in fs}) == 3
    # control: a short signature hashes the same way, and the displayed
    # signature keeps its own cap
    assert _hashed("def f(a: int) -> int: pass") == "(int)int"
    wide = "def f(" + ", ".join(f"p{i}: int" for i in range(60)) + "): pass"
    assert _hashed(wide) == "(" + ",".join(["int"] * 60) + ")"
    (d / "m.py").write_text(wide + "\n")
    [w] = [s for s in analyze_python(d).symbols if s.name == "f"]
    assert w.signature is not None and len(w.signature) <= 240
