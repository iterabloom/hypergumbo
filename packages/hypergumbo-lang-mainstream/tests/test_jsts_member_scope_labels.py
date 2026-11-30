# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
"""Class field initializers and methods with a computed, string, numeric or
private key label the scope of what they declare; such methods are symbols
(WI-dokos points 2 and 4, stable-id v21).

A JS/TS stable id hashes the chain of scopes enclosing a symbol
(``_jsts_scope``). A class field labelled nothing, so the callbacks of two
field initializers (``f1 = [1].map(x => x)``, ``f2 = ...``) and the locals of
two arrow-valued fields hashed one id, split only by occurrence order. A
method whose key is not an identifier (``[Symbol.iterator]()``,
``['str']()``, ``'s'()``, ``7()``, ``#m()``) had no name read: it emitted no
symbol and labelled nothing, so its locals tied with those of every other
such method and of the fields.

A field now labels the chain as a variable does: its name, with its
function value's hashed signature when it holds one, ``static`` in front of
a static field. A method's key is read whatever its form: a literal key is
its text (``['str']`` and ``'str'`` are the key ``str``), any other computed
key is its expression in brackets, layout-free (``[Symbol.iterator]``), a
private name keeps its ``#``.

Left tied: two fields or methods with one key (a redeclaration) and two
computed keys spelled alike.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.js_ts import analyze_javascript

CLASS = (
    "class A {\n"
    "  f1 = [1].map(x => x);\n"
    "  f2 = [1].map(x => x);\n"
    "  g1 = () => { function h() {} };\n"
    "  g2 = () => { function h() {} };\n"
    "  static f1 = [1].map(x => x);\n"
    "  [Symbol.iterator]() { function h() {} }\n"
    "  ['str']() { function h() {} }\n"
    "  's'() { function h() {} }\n"
    "  7() { function h() {} }\n"
    "  #m() { function h() {} }\n"
    "  [k + 1]() { function h() {} }\n"
    "}\n"
)


def _symbols(root: Path, name: str, text: str) -> list[Symbol]:
    root.mkdir(parents=True)
    (root / name).write_text(text)
    return sorted(
        (s for s in analyze_javascript(root).symbols if s.kind != "file"),
        key=lambda s: (s.span.start_line, s.span.start_col),
    )


@pytest.mark.parametrize("name", ["a.js", "a.ts"])
def test_field_initializer_locals_are_apart(tmp_path: Path, name: str) -> None:
    syms = _symbols(tmp_path / "r", name, CLASS)
    callbacks = [s.stable_id for s in syms if s.name == "_cb_map"]
    assert len(callbacks) == 3  # reach: f1, f2, static f1
    assert len(set(callbacks)) == 3
    hs = [s.stable_id for s in syms if s.name == "h"]
    assert len(hs) == 8  # reach: g1, g2 and the six methods
    assert len(set(hs)) == 8


@pytest.mark.parametrize("name", ["a.js", "a.ts"])
def test_methods_with_any_key_are_symbols(tmp_path: Path, name: str) -> None:
    syms = _symbols(tmp_path / "r", name, CLASS)
    methods = [s.name for s in syms if s.kind == "method"]
    assert methods == [
        "A.[Symbol.iterator]", "A.str", "A.s", "A.7", "A.#m", "A.[k + 1]",
    ]
    assert all(s.stable_id for s in syms if s.kind == "method")


@pytest.mark.parametrize("name", ["a.js", "a.ts"])
def test_computed_key_field_labels_its_initializer(tmp_path: Path, name: str) -> None:
    """A computed-key field is read as a computed-key method is: its callback
    no longer ties with a callback of the ``extends`` expression."""
    syms = _symbols(tmp_path / "r", name, (
        "class A extends M([1].map(x => x)) {\n  [k] = [1].map(x => x)\n}\n"
    ))
    ids = [s.stable_id for s in syms if s.name == "_cb_map"]
    assert len(ids) == 2 and len(set(ids)) == 2


def test_computed_key_is_read_layout_free(tmp_path: Path) -> None:
    a = _symbols(tmp_path / "a", "a.ts", "class A {\n  [Symbol.iterator]() { function h() {} }\n}\n")
    b = _symbols(tmp_path / "b", "a.ts", "class A {\n  [ Symbol . iterator ]() { function h() {} }\n}\n")
    assert [s.name for s in a] == ["A", "A.[Symbol.iterator]", "h"]  # reach
    assert [(s.name, s.stable_id) for s in a] == [(s.name, s.stable_id) for s in b]


def test_one_key_two_spellings_is_one_key(tmp_path: Path) -> None:
    """``['str']()`` and ``'str'()`` declare the same member: one label."""
    a = _symbols(tmp_path / "a", "a.ts", "class A {\n  ['str']() { function h() {} }\n}\n")
    b = _symbols(tmp_path / "b", "a.ts", "class A {\n  'str'() { function h() {} }\n}\n")
    assert [s.name for s in a] == ["A", "A.str", "h"]  # reach
    assert [(s.name, s.stable_id) for s in a] == [(s.name, s.stable_id) for s in b]


def test_an_empty_string_key_names_nothing(tmp_path: Path) -> None:
    """``''() {}`` and ``'' = ...`` declare the key ``""``: no name, so no
    method symbol and no label (``jsts_method_name`` answers ``None``, the
    DDG's skip signal); their locals hash the class's chain."""
    import tree_sitter
    import tree_sitter_typescript

    from hypergumbo_lang_mainstream.js_ts import jsts_method_name

    src = "class A {\n  ''() { function h() {} }\n  '' = [1].map(x => x);\n}\n"
    syms = _symbols(tmp_path / "r", "a.ts", src)
    assert [s.name for s in syms] == ["A", "h", "_cb_map"]
    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_typescript.language_typescript()))
    stack, method = [parser.parse(src.encode()).root_node], None
    while stack:
        node = stack.pop()
        if node.type == "method_definition":
            method = node
            break
        stack.extend(node.children)
    assert method is not None and jsts_method_name(method, src.encode()) is None


def test_controls_keep_their_ids(tmp_path: Path) -> None:
    """A callback in an identifier-named method, a local of a static method
    and a local of a top-level function hash what they did (pins read on the
    base arm, dev 1f7bc8914)."""
    syms = _symbols(tmp_path / "r", "a.ts", (
        "class A {\n  m() { [1].map(x => x) }\n  static s(a) { function h() {} }\n}\n"
        "function top() { function h() {} }\n"
    ))
    by = {(s.name, s.span.start_line): s.stable_id for s in syms}
    assert by[("_cb_map", 2)] == STABLE_ID_PREFIX + "6fe5bf17cebf7be2"
    assert by[("h", 3)] == STABLE_ID_PREFIX + "ef5d9a1a912612b5"
    assert by[("h", 5)] == STABLE_ID_PREFIX + "f3c3579812e5b688"
    assert by[("A.m", 2)] == STABLE_ID_PREFIX + "8e9fd93afa0d4f84"
