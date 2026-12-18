# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
"""No question the JavaScript/TypeScript pass asks of the nodes around a node
climbs to them.

tree-sitter finds ``node.parent`` by a walk down from the root, so a climb by
``parent`` costs the square of the node's depth, and a climb from every call
of a nest (callbacks in callbacks, a promise chain, an IIFE in an IIFE, a
class expression in a method) the cube of its depth: at depth 1000 such a
file took from 9 minutes to more than 25. The pass reads the nodes around a
node from one walk down (``_js_ancestors``) and hands them to every helper
that walks up (``around``). These tests hold that walk to the climb it
replaces, the pass's output to the output it gives when it climbs, and the
pass to never climbing on the nests that were slow."""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any, Optional, Sequence

import pytest
import tree_sitter
import tree_sitter_javascript
import tree_sitter_typescript

from hypergumbo_core.analyze.base import iter_tree
from hypergumbo_lang_mainstream import js_ts
from hypergumbo_lang_mainstream.js_ts import analyze_javascript

_JS = tree_sitter.Parser(tree_sitter.Language(tree_sitter_javascript.language()))
_TS = tree_sitter.Parser(tree_sitter.Language(tree_sitter_typescript.language_typescript()))

#: Every walk up the pass makes, by the construct it walks through.
_PROGRAM = """\
import { helper } from './lib';
const api = { get: (u) => fetch(u), nested: { deep: function () { return helper(1); } } };
function outer(a) {
  const inner = (b) => helper(a, b);
  p.then(function (x) { return inner(x); }).then((y) => outer(y));
  (function () { g(); })();
  for (const k of ks) { try { use(k); } catch (e) { report(e); } }
  return inner;
}
class Service extends Base {
  /** Runs it. */
  run() { this.step(); helper(); return class Local { m() { this.n(); } }; }
  step() { const f = () => this.run(); f(); }
  field = (z) => this.step(z);
}
module.exports = { outer, Service };
var Typeahead = (function () { function Typeahead() { this.x(); } return Typeahead; })();
"""
_TS_PROGRAM = """\
namespace N {
  export class K<T> {
    f(a: T): a is T { return check(a); }
    g = (b: T) => this.f(b);
  }
  export interface I { h(c: number): void; }
  export enum E { A, B }
}
function isK(x: unknown): x is N.K<number> { return x instanceof N.K; }
"""


def _climbed(node: tree_sitter.Node) -> list[tree_sitter.Node]:
    found = []
    while (parent := node.parent) is not None:
        found.append(parent)
        node = parent
    return found


@pytest.mark.parametrize(
    ("parser", "source"), [(_JS, _PROGRAM), (_TS, _TS_PROGRAM), (_JS, "")], ids=["js", "ts", "empty"])
def test_the_ancestors_are_the_ones_a_climb_finds(
    parser: tree_sitter.Parser, source: str,
) -> None:
    root = parser.parse(source.encode()).root_node
    ancestors = js_ts._js_ancestors(root)
    for node in iter_tree(root):
        assert ancestors(node) == _climbed(node)
        assert ancestors(node) is ancestors(node)
        assert len(ancestors._kept) <= js_ts._JS_ANCESTORS_KEPT


def _plain(o: Any) -> Any:
    if hasattr(o, "to_dict"):
        return o.to_dict()
    if dataclasses.is_dataclass(o):
        return _plain(dataclasses.asdict(o))  # type: ignore[arg-type]
    if isinstance(o, dict):
        return {str(k): _plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_plain(v) for v in o]
    return o


def _output(repo: Path) -> str:
    """The pass's output, with the run's own id (new for each run) left out."""
    result = analyze_javascript(repo)
    assert result.run is not None
    return json.dumps({
        "symbols": [_plain(s) for s in result.symbols],
        "edges": [_plain(e) for e in result.edges],
        "usage_contexts": [_plain(u) for u in result.usage_contexts],
    }, sort_keys=True, default=repr).replace(result.run.execution_id, "run")


def test_the_output_is_the_one_the_pass_gives_when_it_climbs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "lib.js").write_text("export function helper() {}\n")
    (tmp_path / "a.js").write_text(_PROGRAM)
    (tmp_path / "b.ts").write_text(_TS_PROGRAM)
    (tmp_path / "c.js").write_text("g(function(){" * 30 + "h(); outer();" + "});" * 30 + "\n")
    walked = _output(tmp_path)
    monkeypatch.setattr(js_ts, "_js_ancestors", lambda root: _climbed)
    assert _output(tmp_path) == walked
    assert '"helper"' in walked and '"Service.run"' in walked


@pytest.mark.parametrize("nest", [
    "p" + ".then(function(x){ return g(x); })" * 60 + ";\n",
    "g(function(){" * 60 + "h();" + "});" * 60 + "\n",
    "g(() => {" * 60 + "h();" + "});" * 60 + "\n",
    "(function(){" * 60 + "g();" + "})();" * 60 + "\n",
    "class C0 {" + "".join(f"m{i}(){{ return class C{i} {{" for i in range(1, 60)) + "x(){ this.y(); }"
    + "}}" * 59 + "}\n",
    "if (a) g(); " + "else if (a) g(); " * 60 + "else g();\n",
    "var o = " + "{a: function(){ return " * 60 + "f()" + "; }}" * 60 + ";\n",
], ids=["promise", "callback", "arrow_callback", "iife", "class", "else_if", "object"])
def test_no_walk_up_climbs(
    nest: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every helper asked during the pass is handed the nodes around its node:
    none falls back to a climb (``_around`` without ``around``)."""
    (tmp_path / "a.js").write_text(nest + "function w() {\n" + nest + "}\n")
    climbs: list[str] = []
    around = js_ts._around

    def watched(
        node: tree_sitter.Node, given: Optional[Sequence[tree_sitter.Node]],
    ) -> Sequence[tree_sitter.Node]:
        if given is None:
            climbs.append(node.type)
        return around(node, given)

    monkeypatch.setattr(js_ts, "_around", watched)
    result = analyze_javascript(tmp_path)
    assert result.symbols and result.edges  # reach
    assert climbs == []
