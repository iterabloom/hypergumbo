# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
"""Pass 1 of the JavaScript/TypeScript analyzer keeps no file's tree.

A tree-sitter tree takes about twenty times its file's bytes, and the
analyzer's three passes and its whole-repository steps used to hold every
file's tree until the analyzer returned. Pass 1 now keeps what the later
whole-repository steps read (export forms, class ``implements`` names, type
references, a component's module objects) as plain records, and Passes 2 and
3 parse each file again, one at a time.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream import js_ts
from hypergumbo_lang_mainstream.js_ts import (
    _extract_sfc_scripts,
    _get_parser_for_file,
    _parse_js_ts_file,
    _parse_sfc_blocks,
    analyze_javascript,
)
from hypergumbo_core.ir import AnalysisRun


_TS = """import { Base } from './base';
export interface Shape { area(): Area; owner: Owner }
export type Area = Meters | Feet;
export class Square extends Base implements Shape, Drawable<Shape> {
  area(): Area { return helper(this); }
}
export { Square as Box };
module.exports = Square;
"""


def _run() -> AnalysisRun:
    return AnalysisRun.create(pass_id="t", version="t")


def test_a_parsed_file_keeps_records_not_its_tree(tmp_path: Path) -> None:
    path = tmp_path / "shape.ts"
    path.write_text(_TS)
    parser = _get_parser_for_file(path)
    assert parser is not None
    pf, _ = _parse_js_ts_file(path, parser, path.read_bytes(), _run(), tmp_path)
    assert pf.tree is None
    assert pf.export_forms is not None and pf.export_forms.renamed == [("Square", "Box")]
    assert pf.implements_by_class == {"Square": {"Shape", "Drawable"}}
    assert pf.type_references == [("Shape", ["Area", "Owner"]), ("Area", ["Meters", "Feet"])]
    again = pf.parse()
    assert again.root_node.end_byte == len(path.read_bytes())
    assert str(again.root_node) == str(parser.parse(path.read_bytes()).root_node)


def test_a_component_block_keeps_records_and_parses_again(tmp_path: Path) -> None:
    path = tmp_path / "C.vue"
    path.write_text(
        '<template><div/></template>\n'
        '<script lang="tsx">\nimport * as m from "./m";\n'
        'const r = require("./r");\nexport default { render: () => <b/> };\n</script>\n'
    )
    blocks = _extract_sfc_scripts(path.read_text())
    parsed, _ = _parse_sfc_blocks(path, blocks, _run(), repo_root=tmp_path)
    (pf,) = parsed
    assert pf.tree is None
    # Pass 2 reads a block without its module objects; the import scopes
    # read the component's (its own record).
    assert pf.module_objects == frozenset()
    assert pf.component_module_objects == frozenset({"m", "r"})
    assert pf.require_bindings == {"r": "./r"}
    # The block's own grammar (TSX here), not the one its file's suffix names.
    assert not pf.parse().root_node.has_error


def test_passes_2_and_3_parse_each_file_once(tmp_path: Path, monkeypatch) -> None:
    """The steps the records serve still find their edges, and a second run
    that counts the parses gives the same edges."""
    (tmp_path / "base.ts").write_text("export class Base {}\nexport interface Drawable<T> {}\n")
    (tmp_path / "shape.ts").write_text(_TS)
    (tmp_path / "use.js").write_text(
        "const s = require('./shape');\nfunction run() { return s.area(); }\n"
    )
    result = analyze_javascript(tmp_path)
    kinds = {(e.edge_type, e.evidence_type) for e in result.edges}
    assert ("implements", "ast_implements") in kinds
    assert ("references", "ast_type_ref") in kinds
    assert ("extends", "ast_extends") in kinds
    parses: list[int] = []
    real = js_ts._ParsedFile.parse

    def counted(self: js_ts._ParsedFile):  # type: ignore[no-untyped-def]
        parses.append(1)
        return real(self)

    monkeypatch.setattr(js_ts._ParsedFile, "parse", counted)
    again = analyze_javascript(tmp_path)
    # Pass 2 and Pass 3 parse each of the three files once.
    assert len(parses) == 6
    def facts(edges):  # type: ignore[no-untyped-def]
        return [(e.src, e.dst, e.edge_type, e.line, e.evidence_type) for e in edges]

    assert facts(again.edges) == facts(result.edges)
