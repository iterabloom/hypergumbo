# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
"""A ``def`` under an ``if`` / ``try`` / ``with`` / loop / ``match`` of a class
body is a method of the class (WI-sinoz-mafid, one bullet).

The statements of a compound statement in a class body bind in the class
namespace, as a direct ``def`` does: ``C.g`` exists whichever arm defined it.
Only the class body's direct items were read as methods, so such a ``def``
was emitted as a ``function`` with a bare name and the file as its owner.
It is now a ``method`` named ``C.g``, owned by the class: kind and owner are
stable-id inputs, so its id is the id the same ``def`` has written directly
in the class body. A ``def`` nested in a method, and one under a module-level
``if``, are not class-body statements and stay functions.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.py import analyze_python

COMPOUND = (
    "import sys\n"
    "class C:\n"
    "    def plain(self):\n"
    "        self.h()\n"
    "    if sys.version_info >= (3, 8):\n"
    "        def g(self, x): pass\n"
    "    else:\n"
    "        def g(self, x): pass\n"
    "    try:\n"
    "        def h(self): pass\n"
    "    except ImportError:\n"
    "        def e(self): pass\n"
    "    else:\n"
    "        def o(self): pass\n"
    "    finally:\n"
    "        def z(self): pass\n"
    "    with open('x') as f:\n"
    "        def w(self): pass\n"
    "    for _i in ():\n"
    "        def l(self): pass\n"
    "    while False:\n"
    "        def wh(self): pass\n"
    "    match sys.platform:\n"
    "        case 'linux':\n"
    "            def mt(self): pass\n"
    "    class D:\n"
    "        if True:\n"
    "            def dg(self): pass\n"
    "    def m(self):\n"
    "        if True:\n"
    "            def inner(): pass\n"
    "if True:\n"
    "    def top(): pass\n"
)


def _analyze(tmp_path: Path, name: str, source: str):  # type: ignore[no-untyped-def]
    d = tmp_path / name
    d.mkdir()
    (d / "m.py").write_text(source)
    return analyze_python(d)


def test_a_def_under_a_compound_statement_is_a_method(tmp_path: Path) -> None:
    syms = _analyze(tmp_path, "a", COMPOUND).symbols
    by_name: dict[str, list] = {}
    for s in syms:
        by_name.setdefault(s.name, []).append(s)
    for short in ("g", "h", "e", "o", "z", "w", "l", "wh", "mt"):
        assert short not in by_name, short
        assert {s.kind for s in by_name[f"C.{short}"]} == {"method"}, short
        assert {s.qualified_name for s in by_name[f"C.{short}"]} == {f"C.{short}"}
    assert len(by_name["C.g"]) == 2
    [dg] = by_name["D.dg"]
    assert (dg.kind, dg.qualified_name) == ("method", "C.D.dg")
    assert "C.dg" not in by_name  # a nested class's defs are its own
    # controls: a direct method, a def in a method, a module-level ``if``
    assert by_name["C.plain"][0].kind == "method"
    assert by_name["m.inner"][0].kind == "function"
    assert by_name["top"][0].kind == "function"


def test_its_id_is_the_id_of_the_same_def_written_directly(tmp_path: Path) -> None:
    """Kind and owner are the class's: under a ``with`` (no branch arm) the
    id is the direct method's. Under an ``if`` the arm is a label of its own
    (decision C1, test_py_branch_arm_labels), so that id differs from the
    direct method's, and from a module-level function's."""
    under_with = _analyze(tmp_path, "w", (
        "import sys\nclass C:\n    with open('x'):\n        def g(self, x: int): pass\n"
    )).symbols
    under_if = _analyze(tmp_path, "a", (
        "import sys\nclass C:\n    if sys.platform:\n        def g(self, x: int): pass\n"
    )).symbols
    direct = _analyze(tmp_path, "b", (
        "import sys\nclass C:\n    def g(self, x: int): pass\n"
    )).symbols
    module = _analyze(tmp_path, "c", (
        "import sys\nclass C:\n    pass\ndef g(self, x: int): pass\n"
    )).symbols
    [w] = [s for s in under_with if s.name == "C.g"]
    [a] = [s for s in under_if if s.name == "C.g"]
    [b] = [s for s in direct if s.name == "C.g"]
    [c] = [s for s in module if s.name == "g"]
    assert w.stable_id == b.stable_id
    assert len({a.stable_id, b.stable_id, c.stable_id}) == 3


def test_a_call_through_self_reaches_it(tmp_path: Path) -> None:
    result = _analyze(tmp_path, "a", COMPOUND)
    ids = {s.name: s.id for s in result.symbols if s.name in ("C.plain", "C.h")}
    assert len(ids) == 2
    assert any(
        e.edge_type == "calls" and e.src == ids["C.plain"] and e.dst == ids["C.h"]
        for e in result.edges
    )
