# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scip-typescript translation, piece by piece, on hand-built indexes.

The recorded-fixture tests run the same code on the real producer's output;
these isolate each rule so a failure names it.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, List, Optional, Sequence

import pytest

from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.index import symbol_information_kind_values
from hypergumbo_lang_scip_typescript.translate import (
    DROPPED_KINDS,
    ByteColumns,
    _declared_name,
    declare_kinds,
    indexed_paths,
    keep_first_document_per_path,
    keep_last_definition_per_symbol,
    package_roots,
    translate_scip_typescript_to_hg,
    utf16_to_byte_column,
)

PKG = "scip-typescript npm sample 1.0.0 "
KIND = symbol_information_kind_values()
_generated: Any = scip_pb2


def _doc(path: str) -> Any:
    doc = _generated.Document()
    doc.relative_path = path
    return doc


def _define(doc: Any, symbol: str, line: int, *, col: int = 0, width: int = 3,
            extent: Optional[Sequence[int]] = None, hover: str = "", record: bool = True) -> None:
    occ = doc.occurrences.add()
    occ.range.extend([line, col, col + width])
    occ.symbol = symbol
    occ.symbol_roles = 1
    if extent is not None:
        occ.enclosing_range.extend(extent)
    if record:
        info = doc.symbols.add()
        info.symbol = symbol
        if hover:
            info.documentation.append(f"```ts\n{hover}\n```")


def _refer(doc: Any, symbol: str, line: int, col: int = 4) -> None:
    occ = doc.occurrences.add()
    occ.range.extend([line, col, col + 3])
    occ.symbol = symbol


def _index(*docs: Any) -> Any:
    index = _generated.Index()
    index.documents.extend(docs)
    return index


def _file(doc: Any, inside: str, lines: int = 50) -> None:
    """The file's own namespace symbol, as the indexer writes it."""
    parts = inside.split("/")
    symbol = PKG + "".join(f"{p}/" for p in parts[:-1]) + f"`{parts[-1]}`/"
    _define(doc, symbol, 0, width=0, extent=[0, 0, lines, 0], hover=f'module "{parts[-1]}"')


class TestOneDocumentPerPath:
    def test_the_first_copy_is_kept(self) -> None:
        first, second, other = _doc("a.ts"), _doc("a.ts"), _doc("b.ts")
        _define(first, PKG + "`a.ts`/one.", 1)
        _define(second, PKG + "`a.ts`/two.", 1)
        index = _index(first, other, second)
        assert keep_first_document_per_path(index) == 1
        assert [d.relative_path for d in index.documents] == ["a.ts", "b.ts"]
        assert index.documents[0].symbols[0].symbol.endswith("one.")

    def test_an_index_with_no_copy_is_left_as_it_is(self) -> None:
        index = _index(_doc("a.ts"), _doc("b.ts"))
        assert keep_first_document_per_path(index) == 0
        assert len(index.documents) == 2

    def test_the_paths_of_concatenated_runs(self) -> None:
        one, two = _index(_doc("a.ts")), _index(_doc("b.js"), _doc("a.ts"))
        assert indexed_paths(one.SerializeToString() + two.SerializeToString()) == {"a.ts", "b.js"}
        assert indexed_paths(b"") == set()


class TestOneDefinitionPerSymbol:
    def _overloaded(self) -> Any:
        doc = _doc("a.ts")
        symbol = PKG + "`a.ts`/scale()."
        _define(doc, symbol, 1, hover="function scale(a: number): number")
        _define(doc, symbol, 2, hover="function scale(a: number, b: number): number")
        _define(doc, symbol, 3, extent=[3, 0, 5, 1], hover="function scale(a: number, b?: number): number")
        _define(doc, PKG + "`a.ts`/other().", 7, extent=[7, 0, 8, 1], hover="function other(): void")
        _refer(doc, symbol, 7)
        return doc

    def test_the_last_definition_and_its_record_are_kept(self) -> None:
        doc = self._overloaded()
        index = _index(doc)
        assert keep_last_definition_per_symbol(index) == 2
        kept = index.documents[0]
        definitions = [(o.symbol[-8:], o.range[0]) for o in kept.occurrences if o.symbol_roles & 1]
        assert definitions == [("scale().", 3), ("other().", 7)]
        assert (kept.symbols[0].symbol[-8:], kept.symbols[0].documentation[0]) == (
            "scale().", "```ts\nfunction scale(a: number, b?: number): number\n```")
        assert len(kept.symbols) == 2

    def test_references_are_untouched(self) -> None:
        index = _index(self._overloaded())
        keep_last_definition_per_symbol(index)
        references = [o for o in index.documents[0].occurrences if not o.symbol_roles & 1]
        assert len(references) == 1

    def test_a_document_with_one_definition_each_is_left_as_it_is(self) -> None:
        doc = _doc("a.ts")
        _define(doc, PKG + "`a.ts`/f().", 1)
        index = _index(doc)
        assert keep_last_definition_per_symbol(index) == 0
        assert len(index.documents[0].occurrences) == 1

    def test_a_local_defined_twice_is_not_touched(self) -> None:
        doc = _doc("a.ts")
        _define(doc, "local 1", 1)
        _define(doc, "local 1", 2)
        index = _index(doc)
        assert keep_last_definition_per_symbol(index) == 0

    def test_the_reference_then_resolves_to_the_one_record(self) -> None:
        """Left as three records under one string, the reference is ambiguous
        and its edge is dropped."""
        doc = self._overloaded()
        _file(doc, "a.ts")
        symbols, edges = translate_scip_typescript_to_hg(_index(doc).SerializeToString(), run_id="r")
        assert sorted((s.name, s.span.start_line) for s in symbols) == [("other", 8), ("scale", 4)]
        assert [(e.edge_type, e.line) for e in edges] == [("calls", 8)]


class TestKinds:
    @pytest.mark.parametrize(("suffix", "hover", "extent", "expected"), [
        ("Foo#", "class Foo", None, "Class"),
        ("Foo#", "interface Foo", None, "Interface"),
        ("Foo#", "enum Foo", None, "Enum"),
        ("Foo#", "type Foo", None, "TypeAlias"),
        ("f().", "function f(): void", None, "Function"),
        ("Foo#`<constructor>`().", "constructor(): Foo", None, "Constructor"),
        ("Foo#run().", "(method) run(): void", None, "Method"),
        ("Foo#size.", "(property) size: number", None, "Field"),
        ("Foo#Red.", "(enum member) Red", None, "EnumMember"),
        ("Foo#`<get>size`().", "get size: number", None, "Getter"),
        ("Foo#`<set>size`().", "get size: number", None, "Setter"),
        ("f.", "var f: () => void", [1, 0, 3, 1], "Function"),
        ("x.", "var x: number", None, "Variable"),
        ("x.", "const x: number", None, "Variable"),
        ("x.", "let x: () => void", [1, 0, 1, 9], "Function"),
    ])
    def test_the_hover_word_is_the_kind(
        self, suffix: str, hover: str, extent: Optional[List[int]], expected: str,
    ) -> None:
        doc = _doc("a.ts")
        _define(doc, PKG + "`a.ts`/" + suffix, 1, hover=hover, extent=extent)
        index = _index(doc)
        declare_kinds(index)
        assert index.documents[0].symbols[0].kind == KIND[expected]

    @pytest.mark.parametrize(("suffix", "hover"), [
        ("f().(a)", "(parameter) a: number"),
        ("Foo#`<constructor>`().(shapes)", "(property) shapes: Shape[]"),
        ("Foo#[T]", "T: T"),
        ("name0:", "(property) name: string"),
        ("", 'module "a.ts"'),
    ])
    def test_a_symbol_the_syntax_arm_never_models_gets_none(self, suffix: str, hover: str) -> None:
        doc = _doc("a.ts")
        _define(doc, PKG + "`a.ts`/" + suffix, 1, hover=hover)
        index = _index(doc)
        declare_kinds(index)
        assert index.documents[0].symbols[0].kind == 0

    def test_an_unknown_word_or_no_hover_leaves_the_descriptor_to_decide(self) -> None:
        doc = _doc("a.ts")
        _define(doc, PKG + "`a.ts`/Foo#", 1, hover="(alias) class Foo")
        _define(doc, PKG + "`a.ts`/g().", 2)
        _define(doc, PKG + "`a.ts`/h().", 3, hover="function h(): void")
        doc.symbols[2].documentation[0] = "no fence"
        index = _index(doc)
        declare_kinds(index)
        assert [s.kind for s in index.documents[0].symbols] == [0, 0, 0]

    def test_a_kind_the_producer_declared_is_kept(self) -> None:
        doc = _doc("a.ts")
        _define(doc, PKG + "`a.ts`/Foo#", 1, hover="interface Foo")
        doc.symbols[0].kind = KIND["Class"]
        index = _index(doc)
        declare_kinds(index)
        assert index.documents[0].symbols[0].kind == KIND["Class"]

    def test_locals_and_malformed_symbols_are_skipped(self) -> None:
        doc = _doc("a.ts")
        _define(doc, "local 3", 1, hover="function f(): void")
        _define(doc, "not a symbol", 2, hover="function g(): void")
        index = _index(doc)
        declare_kinds(index)
        assert [s.kind for s in index.documents[0].symbols] == [0, 0]

    def test_a_reference_to_a_const_bound_function_is_a_call(self) -> None:
        """Without the kind, the descriptor ``f.`` reads as a variable and the
        edge is ``references``."""
        doc = _doc("a.ts")
        _file(doc, "a.ts")
        _define(doc, PKG + "`a.ts`/f.", 1, extent=[1, 10, 3, 1], hover="var f: () => void")
        _define(doc, PKG + "`a.ts`/x.", 5, hover="var x: number")
        _define(doc, PKG + "`a.ts`/g().", 7, extent=[7, 0, 10, 1], hover="function g(): void")
        _refer(doc, PKG + "`a.ts`/f.", 8)
        _refer(doc, PKG + "`a.ts`/x.", 9)
        symbols, edges = translate_scip_typescript_to_hg(_index(doc).SerializeToString(), run_id="r")
        assert sorted((s.name, s.kind) for s in symbols) == [
            ("f", "function"), ("g", "function"), ("x", "variable")]
        assert sorted((e.edge_type, e.line) for e in edges) == [("calls", 9), ("references", 10)]


class TestNamesAndPlaces:
    @pytest.mark.parametrize(("emitted", "declared"), [
        ("<constructor>", "constructor"), ("<get>size", "size"), ("<set>size", "size"),
        ("size", "size"), ("<get>", "<get>"), ("<other>x", "<other>x"),
    ])
    def test_the_declared_name(self, emitted: str, declared: str) -> None:
        assert _declared_name(emitted) == declared

    def test_accessors_keep_their_kinds_under_one_name(self) -> None:
        doc = _doc("a.ts")
        _file(doc, "a.ts")
        _define(doc, PKG + "`a.ts`/Foo#", 1, extent=[1, 0, 9, 1], hover="class Foo")
        _define(doc, PKG + "`a.ts`/Foo#`<get>size`().", 2, hover="get size: number")
        _define(doc, PKG + "`a.ts`/Foo#`<set>size`().", 5, hover="get size: number")
        _define(doc, PKG + "`a.ts`/Foo#`<constructor>`().", 7, extent=[7, 2, 8, 3], hover="constructor(): Foo")
        symbols, _ = translate_scip_typescript_to_hg(_index(doc).SerializeToString(), run_id="r")
        assert sorted((s.span.start_line, s.kind, s.name) for s in symbols) == [
            (2, "class", "Foo"), (3, "getter", "size"), (6, "setter", "size"),
            (8, "constructor", "constructor")]
        assert all(s.id.endswith(f":{s.name}:{s.kind}") for s in symbols), "the id is minted again"

    def test_a_type_alias_takes_the_syntax_arms_word(self) -> None:
        doc = _doc("a.ts")
        _define(doc, PKG + "`a.ts`/Sides#", 1, extent=[1, 0, 1, 20], hover="type Sides")
        (symbol,) = translate_scip_typescript_to_hg(_index(doc).SerializeToString(), run_id="r")[0]
        assert (symbol.kind, symbol.id.rsplit(":", 1)[-1]) == ("type", "type")

    def test_a_function_bound_on_an_earlier_line_is_placed_where_it_starts(self) -> None:
        doc = _doc("a.ts")
        _define(doc, PKG + "`a.ts`/label.", 4, col=13, extent=[5, 2, 7, 3], hover="var label: () => string")
        (symbol,) = translate_scip_typescript_to_hg(_index(doc).SerializeToString(), run_id="r")[0]
        assert (symbol.span.start_line, symbol.span.end_line, symbol.span.start_col) == (6, 6, 2)
        assert ":6-6:label:function" in symbol.id

    def test_a_name_inside_its_extent_stays_on_its_token(self) -> None:
        doc = _doc("a.ts")
        _define(doc, PKG + "`a.ts`/f().", 4, col=9, extent=[4, 0, 6, 1], hover="function f(): void")
        (symbol,) = translate_scip_typescript_to_hg(_index(doc).SerializeToString(), run_id="r")[0]
        assert (symbol.span.start_line, symbol.span.start_col) == (5, 9)

    def test_every_record_names_the_run(self) -> None:
        doc = _doc("a.ts")
        _define(doc, PKG + "`a.ts`/f().", 1, hover="function f(): void")
        symbols, _ = translate_scip_typescript_to_hg(_index(doc).SerializeToString(), run_id="run-7")
        assert [s.origin_run_id for s in symbols] == ["run-7"]


class TestWhatIsDropped:
    def test_the_dropped_kinds(self) -> None:
        assert DROPPED_KINDS == {"parameter", "type_parameter", "declaration", "namespace"}

    def test_no_edge_is_sourced_at_a_file(self) -> None:
        """A reference in top-level code has the file's namespace as its only
        enclosing Definition; with the namespace gone the edge has no source."""
        doc = _doc("a.ts")
        _file(doc, "a.ts")
        _define(doc, PKG + "`a.ts`/f().", 1, extent=[1, 0, 3, 1], hover="function f(): void")
        _refer(doc, PKG + "`a.ts`/f().", 9)
        symbols, edges = translate_scip_typescript_to_hg(_index(doc).SerializeToString(), run_id="r")
        assert [s.name for s in symbols] == ["f"] and edges == []

    def test_no_edge_is_sourced_at_a_file_even_with_its_record_kept(
            self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The rule is the encloser's, not the dropped record's: with the
        namespace record kept, top-level code still has no caller."""
        import hypergumbo_lang_scip_typescript.translate as translate

        monkeypatch.setattr(translate, "DROPPED_KINDS", frozenset({"parameter"}))
        doc = _doc("a.ts")
        _file(doc, "a.ts")
        _define(doc, PKG + "`a.ts`/f().", 1, extent=[1, 0, 3, 1], hover="function f(): void")
        _refer(doc, PKG + "`a.ts`/f().", 9)
        symbols, edges = translate_scip_typescript_to_hg(_index(doc).SerializeToString(), run_id="r")
        assert {s.kind for s in symbols} == {"namespace", "function"}
        assert edges == []

    def test_a_reference_to_a_library_is_no_edge(self) -> None:
        doc = _doc("a.ts")
        _file(doc, "a.ts")
        _define(doc, PKG + "`a.ts`/f().", 1, extent=[1, 0, 3, 1], hover="function f(): void")
        _refer(doc, "scip-typescript npm typescript 5.9.3 lib/`lib.es5.d.ts`/Array#map().", 2)
        _, edges = translate_scip_typescript_to_hg(_index(doc).SerializeToString(), run_id="r")
        assert edges == []


class TestTheCalleeToken:
    """``meta["callee_token"]`` on a call: the reference's token, its column in
    UTF-8 bytes as the syntax arm counts it."""

    def _call_at(self, col: int) -> Any:
        doc = _doc("a.ts")
        _define(doc, PKG + "`a.ts`/g().", 0, extent=[0, 0, 3, 1], hover="function g(): void")
        _define(doc, PKG + "`a.ts`/f().", 5, extent=[5, 0, 6, 1], hover="function f(): void")
        _refer(doc, PKG + "`a.ts`/f().", 1, col=col)
        return _index(doc).SerializeToString()

    def test_a_call_carries_its_token(self) -> None:
        _, edges = translate_scip_typescript_to_hg(self._call_at(20), run_id="r")
        (call,) = edges
        assert (call.edge_type, call.line, call.meta["callee_token"]) == ("calls", 2, [2, 20])

    def test_the_column_is_read_in_bytes_from_the_file(self, tmp_path: Path) -> None:
        """``"é😀" + f()``: 13 characters before ``f``, 14 UTF-16 code units
        (the indexer's column), 17 bytes."""
        line = '  x = "é😀" + f();'
        (tmp_path / "a.ts").write_text(f"function g() {{\n{line}\n}}\n", encoding="utf-8")
        assert line.index("f()") == 13
        _, edges = translate_scip_typescript_to_hg(self._call_at(14), run_id="r", repo_root=tmp_path)
        (call,) = edges
        assert call.meta["callee_token"] == [2, len(line[:13].encode("utf-8"))] == [2, 17]

    @pytest.mark.parametrize(("line", "utf16", "byte"), [
        ("plain();", 0, 0), ("plain();", 5, 5),
        ("é + f()", 4, 5), ("😀 f()", 3, 5), ("😀 f()", 2, 4), ("é", 9, 10),
    ])
    def test_utf16_to_bytes(self, line: str, utf16: int, byte: int) -> None:
        assert utf16_to_byte_column(line, utf16) == byte

    def test_a_file_that_cannot_be_read_keeps_the_indexers_column(self, tmp_path: Path) -> None:
        columns = ByteColumns(tmp_path)
        assert columns("missing.ts", 0, 7) == (1, 7)
        assert ByteColumns(None)("a.ts", 3, 7) == (4, 7)
        (tmp_path / "short.ts").write_text("é\n", encoding="utf-8")
        assert ByteColumns(tmp_path)("short.ts", 5, 7) == (6, 7), "a line past the file's end"


class TestPackages:
    def _two_packages(self) -> Any:
        """Two copies of one template: same package name, same inside paths."""
        docs = []
        for root in ("one/", "two/"):
            lib, app = _doc(root + "src/lib.ts"), _doc(root + "src/app.ts")
            _file(lib, "src/lib.ts")
            _define(lib, PKG + "src/`lib.ts`/help().", 1, extent=[1, 0, 2, 1], hover="function help(): void")
            _file(app, "src/app.ts")
            _define(app, PKG + "src/`app.ts`/main().", 1, extent=[1, 0, 4, 1], hover="function main(): void")
            _refer(app, PKG + "src/`lib.ts`/help().", 2)
            docs += [lib, app]
        return _index(*docs)

    def test_the_root_is_what_precedes_the_inside_path(self) -> None:
        assert package_roots(self._two_packages()) == {
            "one/src/lib.ts": "one/", "one/src/app.ts": "one/",
            "two/src/lib.ts": "two/", "two/src/app.ts": "two/"}

    def test_a_package_at_the_repository_root(self) -> None:
        doc = _doc("src/lib.ts")
        _file(doc, "src/lib.ts")
        assert package_roots(_index(doc)) == {"src/lib.ts": ""}

    def test_a_document_with_no_fitting_file_symbol_has_no_root(self) -> None:
        strange, bare, broken = _doc("x/elsewhere.ts"), _doc("y.ts"), _doc("z.ts")
        _file(strange, "src/lib.ts")
        _define(bare, PKG + "`y.ts`/f().", 1)
        _define(broken, "not a symbol", 0)
        _define(broken, "local 1", 1)
        _refer(broken, PKG + "`z.ts`/", 2)
        assert package_roots(_index(strange, bare, broken)) == {}

    def test_a_reference_is_read_against_its_own_package(self) -> None:
        symbols, edges = translate_scip_typescript_to_hg(
            self._two_packages().SerializeToString(), run_id="r")
        by_id = {s.id: s for s in symbols}
        assert sorted((by_id[e.src].path, by_id[e.dst].path) for e in edges) == [
            ("one/src/app.ts", "one/src/lib.ts"), ("two/src/app.ts", "two/src/lib.ts")]

    def test_what_no_rule_decides_is_dropped_and_reported(self) -> None:
        """A third file outside both packages names the shared string: neither
        its Document nor its package holds a record, so the edge is refused."""
        index = self._two_packages()
        outside = _doc("tool.ts")
        _file(outside, "tool.ts")
        _define(outside, PKG + "`tool.ts`/run().", 1, extent=[1, 0, 4, 1], hover="function run(): void")
        _refer(outside, PKG + "src/`lib.ts`/help().", 2)
        index.documents.append(outside)
        logged: List[str] = []
        _, edges = translate_scip_typescript_to_hg(index.SerializeToString(), run_id="r", log=logged.append)
        assert len(edges) == 2
        assert len(logged) == 1 and "help()." in logged[0]

    def test_nothing_refused_logs_nothing_and_no_log_is_fine(self) -> None:
        logged: List[str] = []
        data = self._two_packages().SerializeToString()
        translate_scip_typescript_to_hg(data, run_id="r", log=logged.append)
        assert logged == []
        index = self._two_packages()
        outside = _doc("tool.ts")
        _define(outside, PKG + "`tool.ts`/run().", 1, extent=[1, 0, 4, 1], hover="function run(): void")
        _refer(outside, PKG + "src/`lib.ts`/help().", 2)
        index.documents.append(outside)
        translate_scip_typescript_to_hg(index.SerializeToString(), run_id="r")
