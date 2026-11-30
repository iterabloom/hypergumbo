# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/jupyter.py
"""A notebook cell and the same code in a ``.py`` file keep one formula.

``jupyter.py`` takes py.py's identity formula (``python_callable_stable_id``,
``_compute_stable_id``, ``python_scope_labels``) anchored on the notebook
file. Two py.py changes of stable-id scheme v21 are read through jupyter.py's
own code, not through the shared formula, so they are brought here:

* a ``def`` under an ``if`` / ``try`` / ``with`` of a class body is a method
  of the class (WI-sinoz-mafid): py.py finds a class body's defs with
  ``_class_body_defs``, and so does jupyter.py now. A notebook method is
  emitted by its class as ``Class.m``; before, such a ``def`` was a function
  named ``g``;
* a branch arm is a label of the identity chain, by its keyword
  (decision C1, WI-vijov): py.py passes ``arms=True`` to
  ``python_scope_labels``, and so does jupyter.py now, so the two ``def f``
  of a ``try`` / ``except`` in a cell no longer tie.

The anchor differs by construction (``make_file_stable_id("jupyter", ...)``
vs ``("python", ...)``), so "the same id" means: the id each producer emits
is the shared formula over the same inputs, each on its own anchor.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

from hypergumbo_core.analyze.base import make_file_stable_id, resolving_type_names
from hypergumbo_lang_mainstream.jupyter import analyze_jupyter
from hypergumbo_lang_mainstream.py import (
    _compute_stable_id,
    _python_visibility_modifiers,
    analyze_python,
    python_callable_stable_id,
    python_scope_labels,
    python_type_names,
)

NB = "nb/demo.ipynb"


def _notebook(root: Path, source: str) -> list:
    path = root / NB
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "nbformat": 4, "nbformat_minor": 5,
        "metadata": {"language_info": {"name": "python"}},
        "cells": [{"cell_type": "code", "metadata": {}, "outputs": [],
                   "execution_count": None,
                   "source": source.splitlines(keepends=True)}],
    }))
    return analyze_jupyter(root).symbols


CLASS_BODY = (
    "import sys\n"
    "class C:\n"
    "    def plain(self): pass\n"
    "    if sys.platform:\n        def g(self): pass\n"
    "    try:\n        def h(self): pass\n    except ImportError:\n        pass\n"
    "    with open('x'):\n        def w(self): pass\n"
    "    def m(self):\n        if True:\n            def inner(): pass\n"
)


def test_a_def_under_a_compound_statement_of_a_class_body_is_a_method(
    tmp_path: Path,
) -> None:
    syms = _notebook(tmp_path, CLASS_BODY)
    names = [s.name for s in syms]
    for short in ("g", "h", "w"):
        assert short not in names, short
        assert names.count(f"C.{short}") == 1, short
    # controls: a direct method, and a def nested in a method
    assert names.count("C.plain") == 1
    assert names.count("inner") == 1


def test_it_is_shaped_like_a_direct_notebook_method(tmp_path: Path) -> None:
    """Under a ``with`` (no branch arm) the method's id is the direct
    method's: kind, owner and chain are a direct method's."""
    held = _notebook(tmp_path / "a", "class C:\n    with open('x'):\n        def g(self, x): pass\n")
    direct = _notebook(tmp_path / "b", "class C:\n    def g(self, x): pass\n")
    [a] = [s for s in held if s.name == "C.g"]
    [b] = [s for s in direct if s.name == "C.g"]
    assert (a.kind, a.stable_id) == (b.kind, b.stable_id)


ARMS = (
    "import sys\n"
    "try:\n    def f(x): pass\nexcept ImportError:\n    def f(x): pass\n"
    "if sys.platform:\n    class K: pass\nelse:\n    class K: pass\n"
    "def outer():\n    if sys.platform:\n        def h(): pass\n"
    "def top(x): return x\n"
)


def _formula(source: str, lang: str, path: str) -> dict[int, str]:
    """The stable id the shared formula gives each top-level-or-nested
    function and class of ``source``, by line, on the ``(lang, path)``
    anchor: py.py's function formula (kind ``function``, the file as owner,
    the chain with its branch arms) and its class formula."""
    tree = ast.parse(source)
    parents = {id(c): p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    anchor = make_file_stable_id(lang, path)
    out: dict[int, str] = {}
    with resolving_type_names(python_type_names(tree)):
        for node in ast.walk(tree):
            chain = python_scope_labels(node, parents, arms=True) + [getattr(node, "name", "")]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out[node.lineno] = python_callable_stable_id(
                    node, "function", anchor, _python_visibility_modifiers(node.name),
                    name=node.name, qualified_name=".".join(chain),
                )
            elif isinstance(node, ast.ClassDef):
                out[node.lineno] = _compute_stable_id(
                    node, containing_stable_id=anchor, name=node.name,
                    qualified_name=".".join(chain),
                )
    return out


def test_a_cell_and_a_module_take_one_formula_with_arms(tmp_path: Path) -> None:
    nb = {s.span.start_line: s.stable_id for s in _notebook(tmp_path / "n", ARMS)
          if s.kind in ("function", "class")}
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "m.py").write_text(ARMS)
    py = {s.span.start_line: s.stable_id for s in analyze_python(tmp_path / "p").symbols
          if s.kind in ("function", "class")}
    assert set(nb) == set(py) == {3, 5, 7, 9, 10, 12, 13}
    assert nb == _formula(ARMS, "jupyter", NB)
    assert py == _formula(ARMS, "python", "m.py")
    # the arms of one try / if no longer tie in the notebook
    assert nb[3] != nb[5] and nb[7] != nb[9]


def test_a_def_outside_any_arm_keeps_its_id(tmp_path: Path) -> None:
    """Control: a ``with`` is no arm; the def under it hashes the chain of
    the same def at the top level of the cell."""
    held = _notebook(tmp_path / "a", "with open('x'):\n    def f(x): pass\n")
    top = _notebook(tmp_path / "b", "def f(x): pass\n")
    branch = _notebook(tmp_path / "c", "if True:\n    def f(x): pass\n")
    [a] = [s.stable_id for s in held if s.name == "f"]
    [b] = [s.stable_id for s in top if s.name == "f"]
    [c] = [s.stable_id for s in branch if s.name == "f"]
    assert a == b != c


def test_a_notebook_method_under_an_arm_has_the_arm_in_its_chain(tmp_path: Path) -> None:
    syms = _notebook(tmp_path, "import sys\nclass C:\n    if sys.platform:\n"
                     "        def g(self): pass\n    else:\n        def g(self): pass\n")
    ids = [s.stable_id for s in syms if s.name == "C.g"]
    assert len(ids) == 2 and ids[0] != ids[1]
