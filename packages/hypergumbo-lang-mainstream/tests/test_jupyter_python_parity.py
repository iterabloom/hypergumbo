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
  named ``g``.

The anchor differs by construction (``make_file_stable_id("jupyter", ...)``
vs ``("python", ...)``), so "the same id" means: the id each producer emits
is the shared formula over the same inputs, each on its own anchor.
"""

from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_lang_mainstream.jupyter import analyze_jupyter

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
