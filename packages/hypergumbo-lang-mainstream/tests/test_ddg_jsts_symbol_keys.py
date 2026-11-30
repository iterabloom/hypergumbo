# SPDX-License-Identifier: AGPL-3.0-or-later
"""The javascript / typescript DDG stores each callable under the key the taint
walk asks for (WI-sakir, WI-jopuf).

``_ddg_taint_reaches`` gates on ``source_fn in ddg_symbols``, where
``source_fn`` is the ANALYZER's symbol id. A class method is a
``method_definition`` node, so a spec that walks only ``function_declaration``
never walks a method at all, and one that walks it without the analyzer's
naming stores it under an unreachable key (the WI-ripas shape).

``js_ts.py`` decides a method's name and kind slot -- ``Class.method`` from the
nearest enclosing ``class_declaration``, and ``method`` / ``getter`` /
``setter`` from a ``get``/``set`` child -- in ``jsts_method_name`` /
``jsts_method_kind``, and both the analyzer and the spec call them.
Re-deriving that decision in the spec would be a second copy of a production
judgement, free to drift.

Plain ``function_declaration`` keys match too (a nested function is named bare
by BOTH producers) and are pinned here so they stay that way.

THE PATH SLOT IS NORMALISED, DELIBERATELY AND VISIBLY, as in the python
sibling: the two producers can be handed different root semantics.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import dataflow_scope
from hypergumbo_core.ddg_build import build_repo_ddg
from hypergumbo_lang_mainstream.js_ts import analyze_javascript

_SRC = """
function top(a) {
  const x = a + 1;
  function inner(b) {
    const y = b + x;
    return y;
  }
  return inner(x);
}
class Outer {
  meth(p) {
    const q = p + 1;
    return q;
  }
  get g() {
    const r = this.v;
    return r;
  }
  set g(val) {
    const s = val;
    this.v = s;
  }
  static st(z) {
    const w = z;
    return w;
  }
}
function wrap() {
  class Inner {
    deep(d) {
      const e = d;
      return e;
    }
  }
  return Inner;
}
"""

_CALLABLE_KINDS = ("function", "method", "getter", "setter")


def _basename_path_slot(symbol_id: str) -> str:
    parts = symbol_id.split(":")
    parts[1] = parts[1].rsplit("/", 1)[-1]
    return ":".join(parts)


def _both_arms(tmp_path: Path, ext: str, language: str) -> tuple[set[str], set[str]]:
    root = tmp_path / "proj"
    root.mkdir(parents=True, exist_ok=True)
    (root / f"n.{ext}").write_text(_SRC)
    # INV-zunik: def/use extractors register by import side-effect; an empty
    # registry would make every assertion below vacuously true.
    dataflow_scope.ensure_def_use_extractors_registered()
    ddg = build_repo_ddg(root, languages=(language,))
    analyzer = analyze_javascript(root)
    return (
        {_basename_path_slot(k) for k in ddg.ddg_symbols},
        {
            _basename_path_slot(s.id)
            for s in analyzer.symbols
            if s.kind in _CALLABLE_KINDS and s.language == language
        },
    )


# Every extension the analyzer reads (WI-fovus): a spec that walked only
# ``*.js`` / ``*.ts`` would store nothing for the other six arms.
_ARMS = pytest.mark.parametrize(
    ("ext", "language"), [
        ("js", "javascript"), ("mjs", "javascript"), ("cjs", "javascript"),
        ("jsx", "javascript"), ("ts", "typescript"), ("tsx", "typescript"),
        ("mts", "typescript"), ("cts", "typescript"),
    ],
)


@_ARMS
def test_the_fixture_reaches_the_machinery(tmp_path: Path, ext: str, language: str) -> None:
    ddg_keys, analyzer_ids = _both_arms(tmp_path, ext, language)
    assert ddg_keys, "DDG stored nothing — the assertions would be vacuous"
    assert analyzer_ids, "analyzer produced no callables"


@_ARMS
def test_every_callable_is_stored_under_the_key_the_walk_asks(
    tmp_path: Path, ext: str, language: str,
) -> None:
    ddg_keys, analyzer_ids = _both_arms(tmp_path, ext, language)
    assert sorted(analyzer_ids - ddg_keys) == []


@_ARMS
def test_the_ddg_invents_no_key_the_analyzer_never_produces(
    tmp_path: Path, ext: str, language: str,
) -> None:
    ddg_keys, analyzer_ids = _both_arms(tmp_path, ext, language)
    assert sorted(ddg_keys - analyzer_ids) == []


@_ARMS
def test_the_slots_themselves(tmp_path: Path, ext: str, language: str) -> None:
    ddg_keys, _ = _both_arms(tmp_path, ext, language)
    suffixes = {k.split(":", 3)[3] for k in ddg_keys}
    assert {
        "top:function", "inner:function", "wrap:function",
        "Outer.meth:method", "Outer.g:getter", "Outer.g:setter",
        "Outer.st:method", "Inner.deep:method",
    } <= suffixes


def test_a_computed_method_name_is_keyed_as_the_analyzer_keys_it(tmp_path: Path) -> None:
    """``[Symbol.iterator]() {}`` carries no identifier. Since v21 the shared
    namer reads its key in brackets (``jsts_member_key``, WI-dokos point 4),
    so the analyzer emits ``A.[Symbol.iterator]`` and the DDG stores the
    method under that same key."""
    import tree_sitter
    import tree_sitter_javascript

    from hypergumbo_lang_mainstream.js_ts import jsts_method_name

    src = b"class A { [Symbol.iterator]() { const x = 1; return x; } }"
    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_javascript.language()))
    root = parser.parse(src).root_node
    stack, method = [root], None
    while stack:
        node = stack.pop()
        if node.type == "method_definition":
            method = node
            break
        stack.extend(node.children)
    assert method is not None
    assert jsts_method_name(method, src) == "A.[Symbol.iterator]"

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "c.js").write_text(src.decode())
    dataflow_scope.ensure_def_use_extractors_registered()
    analyzer = {
        _basename_path_slot(s.id) for s in analyze_javascript(proj).symbols if s.kind == "method"
    }
    keys = {_basename_path_slot(k) for k in build_repo_ddg(proj, languages=("javascript",)).ddg_symbols}
    assert len(analyzer) == 1 and analyzer <= keys
