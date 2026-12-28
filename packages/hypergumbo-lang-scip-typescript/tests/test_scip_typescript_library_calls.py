# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a token names outside the repository, as code writes it.

The index names where a library member is DECLARED (``lib.dom.d.ts``,
``Console#log()``); the syntax arm and the I/O catalogue name what code
writes (``console.log``). The translation says the latter in the site table,
one name per token, and the merge pass gives it to a call the syntax arm
left without a module (ADR-0057 section 15.8). The first class holds both to
the recording of the real producer (``library_project/``); the others
isolate each rule on symbol strings copied from real indexes.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from hypergumbo_core.analyze.base import populate_kind_stable_ids
from hypergumbo_core.analyze.merge_producers import merge_producer_records
from hypergumbo_core.ir import Edge
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.sites import LibraryTarget, SiteTable
from hypergumbo_lang_mainstream.js_ts import analyze_javascript
from hypergumbo_lang_scip_typescript.translate import (
    ByteColumns,
    Declared,
    declared,
    defining_packages,
    name_library_token,
    translate_scip_typescript_to_hg,
    written_owner,
    written_receivers,
)
from recorded_scip_typescript_0_4_0 import (
    LIBRARY_PROJECT_COMPLETED,
    LIBRARY_PROJECT_LEFT_AS_WRITTEN,
    LIBRARY_PROJECT_NAMES,
    LIBRARY_PROJECT_NAMES_WITHOUT_THE_TEXT,
    library_project_index_bytes,
    library_project_root,
)

_generated: Any = scip_pb2

LIB = "scip-typescript npm typescript 5.9.3 lib/"
NODE = "scip-typescript npm @types/node 25.9.13 "
OWN = "scip-typescript npm sample 1.0.0 "


def _table(root: Optional[Path]) -> SiteTable:
    sites: SiteTable = {}
    translate_scip_typescript_to_hg(
        library_project_index_bytes(), run_id="scip-run", repo_root=root, sites=sites)
    return sites


def _names(sites: SiteTable) -> Dict[Tuple[str, int, int], Tuple[str, str]]:
    """(path, line, byte column) -> (module, name), for each token whose
    every occurrence is one and the same library member."""
    found: Dict[Tuple[str, int, int], Tuple[str, str]] = {}
    for path, tokens in sites.items():
        for (line, column), entries in tokens.items():
            first = entries[0]
            if isinstance(first, LibraryTarget) and all(entry == first for entry in entries):
                found[(path, line, column)] = (first.module, first.name)
    return found


def _column(path: str, line: int, token: str) -> int:
    """The byte column of the LAST ``token`` on the line: the callee's name
    follows its receiver."""
    text = (library_project_root() / path).read_text().splitlines()[line - 1]
    return len(text[: text.rindex(token)].encode())


def _merged() -> Tuple[List[Any], List[Edge], Any]:
    root = library_project_root()
    syntax = analyze_javascript(root)
    assert syntax.run is not None
    for symbol in syntax.symbols:
        if Path(symbol.path).is_absolute():
            symbol.path = Path(symbol.path).relative_to(root).as_posix()
        symbol.origin_run_id = symbol.origin_run_id or syntax.run.execution_id
    sites: SiteTable = {}
    scip_symbols, scip_edges = translate_scip_typescript_to_hg(
        library_project_index_bytes(), run_id="scip-run", repo_root=root, sites=sites)
    symbols = list(syntax.symbols) + scip_symbols
    populate_kind_stable_ids(symbols)
    edges = list(syntax.edges) + scip_edges
    report = merge_producer_records(symbols, edges, [
        {"execution_id": syntax.run.execution_id, "pass": "javascript"},
        {"execution_id": "scip-run", "pass": "scip_typescript"},
    ], site_references=sites)
    return symbols, edges, report


class TestOnTheRecording:
    def test_what_each_callee_token_names(self) -> None:
        names = _names(_table(library_project_root()))
        for path, line, token, module, name in LIBRARY_PROJECT_NAMES:
            assert names.get((path, line, _column(path, line, token))) == (module, name), (
                path, line, token)

    def test_every_name_carries_the_run_that_stated_it(self) -> None:
        sites = _table(library_project_root())
        stated = {entry.run_id for tokens in sites.values() for entries in tokens.values()
                  for entry in entries if isinstance(entry, LibraryTarget)}
        assert stated == {"scip-run"}

    def test_without_the_text_no_receiver_is_read(self) -> None:
        with_the_text, without = _names(_table(library_project_root())), _names(_table(None))
        differing = sorted(
            (path, line, *without[(path, line, column)])
            for (path, line, column), named in with_the_text.items()
            if without.get((path, line, column)) != named
            and any(row[:2] == (path, line) for row in LIBRARY_PROJECT_NAMES))
        assert differing == sorted(LIBRARY_PROJECT_NAMES_WITHOUT_THE_TEXT)
        assert set(without) == set(with_the_text)

    def test_one_token_is_one_name_whatever_the_index_lists_for_it(self) -> None:
        """The reach: the index does list two declarations for ``fetch`` in
        ``window.fetch``, and three symbols for ``setTimeout``."""
        index = _generated.Index()
        index.ParseFromString(library_project_index_bytes())
        (calls,) = [d for d in index.documents if d.relative_path == "src/calls.ts"]
        at = {(16, 9): set(), (8, 2): set()}  # 0-indexed lines 17 and 9
        for occurrence in calls.occurrences:
            key = tuple(list(occurrence.range)[:2])
            if key in at:
                at[key].add(occurrence.symbol.rsplit("/", 1)[-1] or occurrence.symbol.rsplit("/", 2)[-2] + "/")
        assert at[(16, 9)] == {"WindowOrWorkerGlobalScope#fetch().", "fetch()."}
        assert at[(8, 2)] == {"setTimeout().", "setTimeout/"}
        sites = _table(library_project_root())["src/calls.ts"]
        assert len(set(sites[(17, 9)])) == 1 and len(sites[(17, 9)]) == 3
        assert len(set(sites[(9, 2)])) == 1 and len(sites[(9, 2)]) == 3

    def test_no_edge_of_the_arm_leaves_the_repository(self) -> None:
        symbols, edges = translate_scip_typescript_to_hg(
            library_project_index_bytes(), run_id="r", repo_root=library_project_root())
        ids = {s.id for s in symbols}
        assert all(e.src in ids and e.dst in ids and e.dst_ref is None for e in edges)

    def test_the_merge_pass_completes_the_calls_left_without_a_module(self) -> None:
        symbols, edges, report = _merged()
        by_id = {s.id: s for s in symbols}
        completed = sorted(
            (e.meta["callee_token"][0], e.dst_ref.module_path, e.dst_ref.name) for e in edges
            if (e.attribution or {}).get("dst_ref") == ["scip_typescript"]
            and by_id[e.src].path == "src/calls.ts")
        assert completed == sorted(LIBRARY_PROJECT_COMPLETED)
        assert report.modules_filled == len(LIBRARY_PROJECT_COMPLETED)
        for edge in edges:
            if (edge.attribution or {}).get("dst_ref") == ["scip_typescript"]:
                assert edge.dst == f"typescript:{edge.dst_ref.module_path}:0-0:{edge.dst_ref.name}:unresolved"
                assert not edge.is_resolved and edge.origin_run_id != "scip-run"

    def test_a_call_the_syntax_arm_names_a_module_for_is_left_as_written(self) -> None:
        symbols, edges, _ = _merged()
        names = _names(_table(library_project_root()))
        by_token = {tuple(e.meta["callee_token"]): e for e in edges
                    if e.edge_type == "calls" and "callee_token" in (e.meta or {})
                    and e.src in {s.id for s in symbols if s.path == "src/calls.ts"}}
        for line, written, named in LIBRARY_PROJECT_LEFT_AS_WRITTEN:
            (token,) = [t for t in by_token if t[0] == line]
            edge = by_token[token]
            assert edge.dst.split(":")[1] == written and edge.attribution is None
            assert names[("src/calls.ts", *token)][0] == named

    def test_a_construction_is_completed_at_the_name_it_constructs(self) -> None:
        """``new Map()``: the syntax arm states the token of ``Map`` on the
        ``instantiates`` edge, the table names the library type there, and
        the edge takes it."""
        symbols, edges, _ = _merged()
        in_calls = {s.id for s in symbols if s.path == "src/calls.ts"}
        (edge,) = [e for e in edges if e.src in in_calls and e.line == 46
                   and e.edge_type == "instantiates"]
        assert edge.dst == "typescript:Map:0-0:Map:unresolved"
        assert edge.meta["callee_token"] == [46, _column("src/calls.ts", 46, "Map")]
        assert edge.attribution == {"dst_ref": ["scip_typescript"]}
        assert ("src/calls.ts", 46, edge.meta["callee_token"][1]) in _names(
            _table(library_project_root()))


class TestWhereASymbolIsDeclared:
    @pytest.mark.parametrize("symbol,scope,types,name,kind,is_global", [
        (LIB + "`lib.dom.d.ts`/Console#log().", (), ("Console",), "log", "method", True),
        (LIB + "`lib.dom.d.ts`/console.", (), (), "console", "value", True),
        (LIB + "`lib.dom.d.ts`/fetch().", (), (), "fetch", "method", True),
        (LIB + "`lib.es5.d.ts`/ArrayConstructor#isArray().", (), ("Array",), "isArray", "method",
         True),
        (LIB + "`lib.es5.d.ts`/DateConstructor#", (), (), "Date", "type", True),
        (LIB + "`lib.es5.d.ts`/Intl/DateTimeFormat#format().", ("Intl",), ("DateTimeFormat",),
         "format", "method", True),
        (LIB + "`lib.es5.d.ts`/Intl/", (), (), "Intl", "namespace", True),
        (NODE + "`fs.d.ts`/`\"node:fs\"`/readFileSync().", ("fs",), (), "readFileSync", "method",
         False),
        (NODE + "`net.d.ts`/`\"node:net\"`/Socket#write().", ("net",), ("Socket",), "write",
         "method", False),
        (NODE + "`net.d.ts`/`\"node:net\"`/Socket#", ("net",), (), "Socket", "type", False),
        (NODE + "`fs.d.ts`/`\"fs\"`/promises/readFile().", ("fs", "promises"), (), "readFile",
         "method", False),
        (NODE + "`process.d.ts`/`\"node:process\"`/global/NodeJS/Process#exit().",
         ("NodeJS",), ("Process",), "exit", "method", True),
        (NODE + "web-globals/`console.d.ts`/global/console.", (), (), "console", "value", True),
        (NODE + "web-globals/`timers.d.ts`/global/setTimeout/", (), (), "setTimeout",
         "namespace", True),
        ("scip-typescript npm @types/react 19.3.4 `index.d.ts`/React/useRef().",
         ("react",), (), "useRef", "method", False),
        ("scip-typescript npm @types/babel__core 7.0.0 `index.d.ts`/transform().",
         ("@babel/core",), (), "transform", "method", False),
        ("scip-typescript npm vitest 3.2.4 dist/`index.d.ts`/MockInstance#mockClear().",
         ("vitest",), ("MockInstance",), "mockClear", "method", False),
        ("scip-typescript npm vitest 3.2.4 dist/`index.d.ts`/JestAssertion#toBe.",
         ("vitest",), ("JestAssertion",), "toBe", "value", False),
        ("scip-typescript npm vitest 3.2.4 types/`vitest.d.ts`/`'vitest'`/suite().",
         ("vitest",), (), "suite", "method", False),
        ("scip-typescript npm @types/chai 5.0.0 `index.d.ts`/global/Chai/Assertion#eql().",
         ("Chai",), ("Assertion",), "eql", "method", True),
    ])
    def test_read_from_the_symbol(
        self, symbol: str, scope: Tuple[str, ...], types: Tuple[str, ...], name: str,
        kind: str, is_global: bool,
    ) -> None:
        found = declared(symbol)
        assert found is not None
        assert (found.scope, found.types, found.name, found.kind, found.platform_global) == (
            scope, types, name, kind, is_global)

    def test_a_type_named_constructor_keeps_its_name(self) -> None:
        found = declared(LIB + "`lib.es5.d.ts`/Constructor#make().")
        assert found is not None and found.types == ("Constructor",)

    def test_a_dependency_s_static_side_keeps_its_name(self) -> None:
        found = declared("scip-typescript npm dep 1.0.0 `index.d.ts`/WidgetConstructor#make().")
        assert found is not None and found.types == ("WidgetConstructor",)

    @pytest.mark.parametrize("symbol", [
        "not a symbol",
        LIB + "`lib.es5.d.ts`/Array#push().(items)",         # a parameter
        OWN + "src/`app.ts`/options0:run().",                # under an object literal
        LIB + "`lib.es5.d.ts`/Array#Inner/push().",          # a namespace under a type
        "scip-typescript npm dep 1.0.0 lib/run().",          # in no file
        NODE + "`fs.d.ts`/",                                 # a file
        NODE + "`fs.d.ts`/`\"node:fs\"`/",                   # an ambient module
        NODE + "`process.d.ts`/`\"node:process\"`/global/",  # the global scope
    ])
    def test_what_is_not_a_declaration_code_names(self, symbol: str) -> None:
        assert declared(symbol) is None


def _member(symbol: str) -> Declared:
    found = declared(symbol)
    assert found is not None
    return found


class TestTheNameOfAToken:
    def test_a_member_is_named_by_its_declaring_type(self) -> None:
        assert name_library_token([_member(LIB + "`lib.es5.d.ts`/Array#push().")], None) == (
            "Array", "push")
        assert name_library_token(
            [_member("scip-typescript npm vitest 3.2.4 dist/`index.d.ts`/JestAssertion#toBe.")],
            None) == ("vitest.JestAssertion", "toBe")

    def test_the_receiver_names_a_member_when_one_was_read(self) -> None:
        assert name_library_token(
            [_member(LIB + "`lib.dom.d.ts`/Console#log().")], "console") == ("console", "log")

    def test_a_receiver_does_not_name_what_is_no_member(self) -> None:
        """``console.fetch`` is not written: a receiver read beside a token
        whose declarations are all of a scope, not of a type, is not used."""
        assert name_library_token(
            [_member(LIB + "`lib.dom.d.ts`/fetch().")], "console") == ("fetch", "fetch")

    def test_what_is_declared_in_the_global_scope_is_its_own_module(self) -> None:
        for symbol, name in ((LIB + "`lib.dom.d.ts`/fetch().", "fetch"),
                             (LIB + "`lib.es5.d.ts`/String.", "String"),
                             (LIB + "`lib.es5.d.ts`/Date#", "Date"),
                             (LIB + "`lib.es5.d.ts`/Intl/", "Intl")):
            assert name_library_token([_member(symbol)], None) == (name, name)

    def test_what_is_declared_in_a_module_or_namespace_is_of_it(self) -> None:
        assert name_library_token(
            [_member(NODE + "`fs.d.ts`/`\"node:fs\"`/readFileSync().")], None) == (
            "fs", "readFileSync")
        assert name_library_token(
            [_member(LIB + "`lib.es5.d.ts`/Intl/DateTimeFormat.")], None) == (
            "Intl", "DateTimeFormat")
        assert name_library_token(
            [_member(NODE + "`net.d.ts`/`\"node:net\"`/Socket#")], None) == ("net", "Socket")

    def test_several_declarations_of_one_token_are_one_name(self) -> None:
        """An overload declared in two library files; an interface merged
        with a value; a method listed beside the global function of its
        name; two declaring types."""
        replace = [_member(LIB + "`lib.es5.d.ts`/String#replace()."),
                   _member(LIB + "`lib.es2015.symbol.wellknown.d.ts`/String#replace().")]
        assert name_library_token(replace, None) == ("String", "replace")
        merged = [_member(LIB + "`lib.es5.d.ts`/Date#"), _member(LIB + "`lib.es5.d.ts`/Date."),
                  _member(LIB + "`lib.es5.d.ts`/DateConstructor#")]
        assert name_library_token(merged, None) == ("Date", "Date")
        fetch = [_member(LIB + "`lib.dom.d.ts`/WindowOrWorkerGlobalScope#fetch()."),
                 _member(LIB + "`lib.dom.d.ts`/fetch().")]
        assert name_library_token(fetch, None) == ("fetch", "fetch")
        assert name_library_token(list(reversed(fetch)), "window") == ("window", "fetch")
        two_types = [_member(LIB + "`lib.dom.d.ts`/ParentNode#append()."),
                     _member(LIB + "`lib.dom.d.ts`/Element#append().")]
        assert name_library_token(two_types, None) == ("Element", "append")
        assert name_library_token(list(reversed(two_types)), None) == ("Element", "append")

    def test_a_declared_constructor_names_its_type_whatever_the_receiver(self) -> None:
        in_a_module = [_member(NODE + "`net.d.ts`/`\"node:net\"`/Socket#`<constructor>`()."),
                       _member(NODE + "`net.d.ts`/`\"node:net\"`/Socket#")]
        assert name_library_token(in_a_module, "net") == ("net", "Socket")
        of_the_global_scope = _member(
            "scip-typescript npm @types/chai 5.0.0 `index.d.ts`/global/Probe#`<constructor>`().")
        assert name_library_token([of_the_global_scope], None) == ("Probe", "Probe")


class TestWhatAMemberIsWrittenOn:
    @pytest.mark.parametrize("symbol,owner", [
        (LIB + "`lib.dom.d.ts`/console.", "console"),
        (LIB + "`lib.es5.d.ts`/Intl/DateTimeFormat.", "Intl.DateTimeFormat"),
        (NODE + "`process.d.ts`/`\"node:process\"`/global/process.", "process"),
        ("scip-typescript npm vitest 3.2.4 dist/`index.d.ts`/vi.", "vitest"),
        # A property of a type is not a name code writes alone.
        (LIB + "`lib.dom.d.ts`/WindowLocalStorage#localStorage.", None),
        # A member of a platform module: the member's own declaration names the module.
        (NODE + "`fs.d.ts`/`\"node:fs\"`/promises.", None),
        # Only a value is a receiver: not a type, a namespace or a function.
        (LIB + "`lib.es5.d.ts`/Date#", None),
        (NODE + "`process.d.ts`/`\"node:process\"`/global/process/", None),
        (LIB + "`lib.dom.d.ts`/fetch().", None),
    ])
    def test_the_owner(self, symbol: str, owner: Optional[str]) -> None:
        assert written_owner(_member(symbol)) == owner


def _occurrence(doc: Any, symbol: str, span: List[int], *, role: int = 0) -> None:
    occ = doc.occurrences.add()
    occ.range.extend(span)
    occ.symbol = symbol
    occ.symbol_roles = role


class TestTheReceiversReadFromTheText:
    CONSOLE = LIB + "`lib.dom.d.ts`/console."

    def _table(self, tmp_path: Any, text: str, spans: List[List[int]]) -> Any:
        (tmp_path / "a.ts").write_text(text, encoding="utf-8")
        doc = _generated.Document()
        doc.relative_path = "a.ts"
        for span in spans:
            _occurrence(doc, self.CONSOLE, span)
        index = _generated.Index()
        index.documents.append(doc)
        return written_receivers(
            index, lambda symbol: "console" if symbol == self.CONSOLE else None,
            ByteColumns(tmp_path))

    def test_the_three_ways_a_member_is_joined(self, tmp_path: Any) -> None:
        text = "console.log(1)\nconsole?.log(1)\nconsole!.log(1)\n"
        table = self._table(tmp_path, text, [[0, 0, 7], [1, 0, 7], [2, 0, 7]])
        assert table == {("a.ts", 1, 8): "console", ("a.ts", 2, 9): "console",
                         ("a.ts", 3, 9): "console"}

    def test_a_token_followed_by_anything_else_is_no_receiver(self, tmp_path: Any) -> None:
        """``String(parseInt(x))``: the next token starts one character on,
        and is not a member."""
        text = "console(log)\nconsole\n  .log(1)\nconsole ?? log\n"
        assert self._table(tmp_path, text, [[0, 0, 7], [1, 0, 7], [3, 0, 7]]) == {}

    def test_the_position_is_in_bytes(self, tmp_path: Any) -> None:
        table = self._table(tmp_path, "é = console.log(1)\n", [[0, 4, 11]])
        assert table == {("a.ts", 1, 13): "console"}

    def test_a_four_number_range_on_one_line_is_a_token(self, tmp_path: Any) -> None:
        table = self._table(tmp_path, "console.log(1)\n", [[0, 0, 0, 7]])
        assert table == {("a.ts", 1, 8): "console"}

    def test_what_is_skipped(self, tmp_path: Any) -> None:
        """A range over two lines, a line the file does not have, a
        definition, a local symbol, a symbol with no owner."""
        (tmp_path / "a.ts").write_text("console.log(1)\n", encoding="utf-8")
        doc = _generated.Document()
        doc.relative_path = "a.ts"
        _occurrence(doc, self.CONSOLE, [0, 0, 1, 7])
        _occurrence(doc, self.CONSOLE, [9, 0, 7])
        _occurrence(doc, self.CONSOLE, [0, 0, 7], role=1)
        _occurrence(doc, "local 3", [0, 0, 7])
        _occurrence(doc, LIB + "`lib.dom.d.ts`/other.", [0, 0, 7])
        index = _generated.Index()
        index.documents.append(doc)
        assert written_receivers(
            index, lambda symbol: "console" if symbol == self.CONSOLE else None,
            ByteColumns(tmp_path)) == {}

    def test_a_file_that_cannot_be_read_gives_nothing(self, tmp_path: Any) -> None:
        doc = _generated.Document()
        doc.relative_path = "missing.ts"
        _occurrence(doc, self.CONSOLE, [0, 0, 7])
        index = _generated.Index()
        index.documents.append(doc)
        assert written_receivers(index, lambda symbol: "console", ByteColumns(tmp_path)) == {}


def _two_documents(*called: str) -> bytes:
    """``app.ts`` defines ``run`` (lines 1 to 5) and references every symbol
    of ``called`` at one token of line 3; ``lib.ts`` defines one function of
    the same package."""
    app, lib = _generated.Document(), _generated.Document()
    app.relative_path, lib.relative_path = "src/app.ts", "src/lib.ts"
    for doc, inside in ((app, "src/`app.ts`/"), (lib, "src/`lib.ts`/")):
        _occurrence(doc, OWN + inside, [0, 0, 0], role=1)
        info = doc.symbols.add()
        info.symbol = OWN + inside
    for doc, symbol, extent in ((app, OWN + "src/`app.ts`/run().", [1, 0, 5, 1]),
                                (lib, OWN + "src/`lib.ts`/help().", [1, 0, 2, 1])):
        occ = doc.occurrences.add()
        occ.range.extend([1, 9, 12])
        occ.symbol = symbol
        occ.symbol_roles = 1
        occ.enclosing_range.extend(extent)
        info = doc.symbols.add()
        info.symbol = symbol
        info.documentation.append("```ts\nfunction f(): void\n```")
    for symbol in called:
        _occurrence(app, symbol, [3, 2, 6])
    index = _generated.Index()
    index.documents.extend([app, lib])
    return bytes(index.SerializeToString())


def _named_at_the_token(*called: str) -> Tuple[Any, ...]:
    sites: SiteTable = {}
    translate_scip_typescript_to_hg(_two_documents(*called), run_id="r", sites=sites)
    return sites["src/app.ts"][(4, 2)]


class TestWhatGetsNoName:
    FETCH = LIB + "`lib.dom.d.ts`/fetch()."

    def test_the_control_a_library_function_is_named(self) -> None:
        assert _named_at_the_token(self.FETCH) == (
            LibraryTarget(module="fetch", name="fetch", run_id="r"),)

    def test_the_packages_the_index_defines_symbols_for(self) -> None:
        index = _generated.Index()
        index.ParseFromString(_two_documents(self.FETCH))
        doc = index.documents[0]
        _occurrence(doc, "not a symbol", [7, 0, 3], role=1)
        _occurrence(doc, "local 1", [8, 0, 3], role=1)
        assert defining_packages(index) == {"sample"}

    def test_a_symbol_of_an_own_package_the_index_holds_no_file_for(self) -> None:
        """A declaration file of the repository that no project includes: its
        symbols carry the repository's package name, and name no library."""
        assert _named_at_the_token(OWN + "types/`ambient.d.ts`/declaredElsewhere().") == (None,)
        assert _named_at_the_token(
            "scip-typescript npm other 1.0.0 types/`ambient.d.ts`/declaredElsewhere().") == (
            LibraryTarget(module="other", name="declaredElsewhere", run_id="r"),)

    def test_a_token_with_one_symbol_this_arm_cannot_name(self) -> None:
        """A library function beside a symbol that parses as no declaration:
        the token is not said to name the function."""
        assert _named_at_the_token(self.FETCH, LIB + "`lib.dom.d.ts`/fetch().(input)") == (
            None, None)

    def test_a_token_that_references_a_record_of_the_repository(self) -> None:
        entries = _named_at_the_token(OWN + "src/`lib.ts`/help().")
        assert len(entries) == 1 and not isinstance(entries[0], LibraryTarget)
        assert entries[0] is not None

    def test_without_a_table_to_fill_nothing_is_named(self) -> None:
        symbols, edges = translate_scip_typescript_to_hg(_two_documents(self.FETCH), run_id="r")
        assert [e for e in edges if e.dst_ref is not None] == []
