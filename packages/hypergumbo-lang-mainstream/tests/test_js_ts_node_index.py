# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
"""One walk per file serves the JS/TS analyzer's filtered passes.

WHY THIS FILE EXISTS. Each filtered pass (imports, ``require`` declarations,
type declarations, React.lazy declarations, the usage-context extractors)
walked the whole tree in Python to pick out one node type: pass 1 walked
every file eleven times, the usage-context pass four to six more, and
``_import_scopes`` once more for ``require`` bindings pass 1 had already
read. The driver now builds one ``_NodeIndex`` per file per pass and keeps
pass 1's ``require`` bindings on the parsed file.

WHAT THESE TESTS PROTECT. The output may not change. The index must hand each
pass the same nodes in the same order as the walk it replaces (passes keep
the LAST binding of a name, so order is output), and the whole analyzer must
emit the same symbols, edges and usage contexts with and without it. The walk
count is pinned with a control that disables the index.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze.base import iter_tree
from hypergumbo_lang_mainstream import js_ts
from hypergumbo_lang_mainstream.js_ts import (
    _CALL_EXPRESSIONS,
    _EXPORT_STATEMENTS,
    _IMPORT_STATEMENTS,
    _PRELOAD_NODES,
    _TS_TYPE_DECLARATION_NODES,
    _VARIABLE_DECLARATIONS,
    _VARIABLE_DECLARATORS,
    _NodeIndex,
    _extract_named_imports,
    _extract_namespace_imports,
    _get_parser_for_file,
    _require_bindings,
    analyze_javascript,
)

_JS = """\
import * as ns from './ns';
import def, { a, b as bee } from './ab';
const fs = require('fs');
const { exec, spawn: sp } = require('child_process');
const LazyPage = React.lazy(() => import('./Page'));
let one = 1, two = require('./two');
function outer() {
  const fs = require('./local-fs');
  return f()(g(h()));
}
const express = require('express');
const app = express();
app.get('/users', listUsers);
server.route({ method: 'GET', path: '/h', handler: hapiHandler });
createRoot(document.getElementById('root')).render(app);
http.createServer(app);
contextBridge.exposeInMainWorld('api', { ping: () => 1 });
new BrowserWindow({ webPreferences: { preload: path.join(__dirname, 'b.ts') } });
export function listUsers(req, res) { return fs.readFileSync(ns.x); }
export default outer;
export { a as alpha };
class Base {}
class Child extends Base { m() { return this.n().o.p(); } }
module.exports = { outer };
"""

_TS = """\
import { Thing } from './thing';
import type { Other } from './other';
interface Shape { area(): number }
type Alias = Shape | Thing;
enum Color { Red }
namespace Space { export class Inner {} }
abstract class Abs { abstract run(): void }
export class Impl extends Abs implements Shape {
  area(): number { return 1; }
  run(): void { const x = require('./y'); }
}
"""

_GROUPS = (
    _IMPORT_STATEMENTS, _VARIABLE_DECLARATORS, _VARIABLE_DECLARATIONS,
    _TS_TYPE_DECLARATION_NODES, _CALL_EXPRESSIONS, _EXPORT_STATEMENTS, _PRELOAD_NODES,
)


def _parse(tmp_path: Path, name: str, text: str) -> tuple[Any, bytes]:
    path = tmp_path / name
    path.write_text(text)
    parser = _get_parser_for_file(path)
    assert parser is not None
    source = path.read_bytes()
    return parser.parse(source), source


def _key(node: Any) -> tuple[str, int, int]:
    return (node.type, node.start_byte, node.end_byte)


@pytest.mark.parametrize("name,text", [("a.js", _JS), ("b.ts", _TS)])
def test_each_group_is_the_filtered_walk_in_order(
    tmp_path: Path, name: str, text: str,
) -> None:
    tree, _ = _parse(tmp_path, name, text)
    index = _NodeIndex(tree.root_node, _GROUPS)
    for group in _GROUPS:
        expected = [_key(n) for n in iter_tree(tree.root_node) if n.type in group]
        got = index.get(group)
        assert got is not None
        assert [_key(n) for n in got] == expected
        # And the fallback walk agrees, when the group was not indexed.
        empty = _NodeIndex(tree.root_node, ())
        assert empty.get(group) is None
        assert [_key(n) for n in js_ts._nodes_of(tree.root_node, group, empty)] == expected
    # Reach: the fixtures hold several nodes of each group they exercise.
    if name == "a.js":
        assert len(index.get(_CALL_EXPRESSIONS) or []) > 8
        assert len(index.get(_VARIABLE_DECLARATIONS) or []) > 10
        assert len(index.get(_PRELOAD_NODES) or []) > len(index.get(_CALL_EXPRESSIONS) or [])
    else:
        assert len(index.get(_TS_TYPE_DECLARATION_NODES) or []) >= 6


def test_order_is_walk_order_not_position_order(tmp_path: Path) -> None:
    """Control: in ``f()(g(h()))`` the walk meets the outer call before the
    inner one that starts at the same byte, so an index that sorted nodes by
    position (as tree-sitter query captures come) would differ."""
    tree, _ = _parse(tmp_path, "a.js", "f()(g(h()));\n")
    walk = [_key(n) for n in _NodeIndex(tree.root_node, _GROUPS).get(_CALL_EXPRESSIONS) or []]
    assert walk != sorted(walk, key=lambda k: (k[1], k[2]))
    assert walk[0][1:] == (0, 11)


def test_last_binding_wins_the_same_way(tmp_path: Path) -> None:
    """``fs`` is bound twice; both forms keep the later (``./local-fs``)."""
    tree, source = _parse(tmp_path, "a.js", _JS)
    index = _NodeIndex(tree.root_node, _GROUPS)
    plain = _require_bindings(tree, source)
    assert plain["fs"] == "./local-fs"
    assert _require_bindings(tree, source, index) == plain
    objects_a: set[str] = set()
    objects_b: set[str] = set()
    assert _extract_namespace_imports(tree, source, objects_a) == \
        _extract_namespace_imports(tree, source, objects_b, index)
    assert objects_a == objects_b
    assert _extract_named_imports(tree, source) == _extract_named_imports(tree, source, index)


def _canonical(result: Any) -> tuple[list[Any], list[Any], list[Any]]:
    def strip(d: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in d.items() if k not in ("origin_run_id", "run_id")}
    return (
        [strip(s.to_dict()) for s in result.symbols],
        [strip(e.to_dict()) for e in result.edges],
        [repr(u) for u in result.usage_contexts],
    )


def _count_root_walks(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    walks: list[int] = []

    def counting(root: Any) -> Any:
        if root.parent is None:
            walks.append(1)
        return iter_tree(root)

    monkeypatch.setattr(js_ts, "iter_tree", counting)
    return walks


def test_the_analyzer_walks_less_and_emits_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "a.js").write_text(_JS)
    (tmp_path / "b.ts").write_text(_TS)
    walks = _count_root_walks(monkeypatch)
    indexed = _canonical(analyze_javascript(tmp_path))
    with_index = len(walks)
    # Control: an index that holds nothing sends every pass back to its walk.
    walks.clear()
    monkeypatch.setattr(_NodeIndex, "get", lambda self, group: None)
    walked = _canonical(analyze_javascript(tmp_path))
    without_index = len(walks)
    assert indexed == walked
    # Reach: the fixture yields symbols, edges and usage contexts, the two
    # preload contexts among them.
    assert indexed[0] and indexed[1] and indexed[2]
    assert sum("contextBridge.exposeInMainWorld" in u for u in indexed[2]) == 1
    assert sum("webPreferences.preload" in u for u in indexed[2]) == 1
    # Per file, the index spares pass 1 eleven walks (the ten filtered walks
    # of the import, require, type-declaration and React.lazy passes, and the
    # one that reads the ``require`` bindings kept for ``_import_scopes``)
    # and the usage-context pass five (express, hapi, bootstrap, http and
    # electron preload run on every file; nextjs and library only on route
    # and index files). The control still builds both indexes, so the
    # difference is exactly that.
    assert without_index - with_index == 2 * (11 + 5)
