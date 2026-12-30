# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-rust-analyzer/src/hypergumbo_lang_rust_analyzer/translate.py
"""The translation's site table says what each token references, and a Rust
call the syntax analyzer left without a module takes one from it.

Read on the recorded aardvark-dns crate (rust-analyzer 1.94.0): the tokens
below are found in the committed source by their text, so a position that
moved would fail here and not be silently re-pinned. The last class runs the
syntax analyzer and the merge pass over the same crate, which is the path a
survey takes once the backend has produced its index.

Not asserted: that a named module is the right one beyond the sites read
below; anything about a call the syntax analyzer emits no edge for.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Optional

import pytest

from hypergumbo_core.analyze.base import populate_kind_stable_ids
from hypergumbo_core.analyze.merge_producers import (
    drop_stubs_no_backend_named,
    merge_producer_records,
)
from hypergumbo_core.ir import Edge
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.sites import LibraryTarget, SiteTable, SiteTarget
from hypergumbo_lang_mainstream.rust import analyze_rust
from hypergumbo_lang_rust_analyzer.translate import translate_scip_to_hg

from recorded_rust_analyzer_1_94_0 import aardvark_dns_crate_root, aardvark_dns_index_bytes

RUN = "uuid:rust-analyzer-run"
CORE = "rust-analyzer cargo core https://github.com/rust-lang/rust/library/core "
STD = "rust-analyzer cargo std https://github.com/rust-lang/rust/library/std "


def _reader(path: str) -> Optional[bytes]:
    try:
        return (aardvark_dns_crate_root() / path).read_bytes()
    except OSError:
        return None


def _table(reader: Any = _reader) -> SiteTable:
    sites: SiteTable = {}
    translate_scip_to_hg(aardvark_dns_index_bytes(), reader, run_id=RUN, sites=sites)
    return sites


@pytest.fixture(scope="module")
def table() -> SiteTable:
    return _table()


def _token(document: str, line: int, name: str) -> tuple[int, int]:
    """Where ``name`` is first written on ``line`` of the committed file."""
    text = (aardvark_dns_crate_root() / document).read_bytes().split(b"\n")[line - 1]
    return line, text.index(name.encode())


def _library(module: str, name: str) -> tuple[LibraryTarget, ...]:
    return (LibraryTarget(module=module, name=name, run_id=RUN),)


class TestWhatATokenNames:
    @pytest.mark.parametrize(("document", "line", "name", "module"), [
        # The file imports the type: ``use std::collections::HashMap``.
        ("src/server/serve.rs", 171, "contains_key", "std::collections::HashMap"),
        # A ``use`` inside ``mod tests { }`` is no module-scope import of the
        # file; another file's writes the path.
        ("src/test/test.rs", 64, "contains_key", "std::collections::HashMap"),
        ("src/test/test.rs", 16, "new", "std::net::Ipv4Addr"),
        # A variant is a member of its enum.
        ("src/test/test.rs", 16, "V4", "std::net::IpAddr"),
        # The prelude: nothing imports ``Option``.
        ("src/main.rs", 68, "unwrap_or", "std::option::Option"),
        ("src/dns/coredns.rs", 123, "from_secs", "std::time::Duration"),
        # A primitive, a prelude trait, a slice: three calls of one chain.
        ("src/dns/coredns.rs", 416, "split", "str"),
        ("src/dns/coredns.rs", 416, "rev", "std::iter::Iterator"),
        ("src/dns/coredns.rs", 416, "join", "slice"),
        # A dependency's type, by the path the file imports it under.
        ("src/dns/coredns.rs", 277, "connect", "hickory_client::client::Client"),
        # A method of a trait impl is the trait's: ``cl.send(req)`` on a
        # ``Client``, through ``DnsHandle``, which the file imports.
        ("src/dns/coredns.rs", 379, "send", "hickory_proto::xfer::dns_handle::DnsHandle"),
        # ``use std::io::prelude::*`` brings ``Write`` in.
        ("src/server/serve.rs", 55, "write_all", "std::io::Write"),
    ])
    def test_a_library_member(
        self, table: SiteTable, document: str, line: int, name: str, module: str,
    ) -> None:
        assert table[document][_token(document, line, name)] == _library(module, name)

    def test_a_function_no_use_declaration_names_is_not_named(self, table: SiteTable) -> None:
        """``tokio::time::timeout(..)`` is written by its full path."""
        token = _token("src/dns/coredns.rs", 123, "timeout")
        assert table["src/dns/coredns.rs"][token] == (None,)

    def test_a_record_of_the_workspace(self, table: SiteTable) -> None:
        token = _token("src/dns/coredns.rs", 94, "process_message")
        (entry,) = table["src/dns/coredns.rs"][token]
        assert isinstance(entry, SiteTarget) and entry.path == "src/dns/coredns.rs"
        assert entry.moniker.endswith("dns/coredns/impl#[CoreDns]process_message().")

    def test_the_table_as_a_whole(self, table: SiteTable) -> None:
        kinds = Counter(
            "nothing" if entry is None else type(entry).__name__
            for tokens in table.values() for entries in tokens.values() for entry in entries)
        assert kinds == {"nothing": 2777, "LibraryTarget": 936, "SiteTarget": 499}
        assert len(table) == 16

    def test_every_library_entry_names_this_run(self, table: SiteTable) -> None:
        assert {
            entry.run_id for tokens in table.values() for entries in tokens.values()
            for entry in entries if isinstance(entry, LibraryTarget)
        } == {RUN}


class TestWhenTheTableIsBuilt:
    def test_without_the_argument_no_file_is_read_for_its_use_table(self) -> None:
        """The use tables are parsed for the site table alone."""
        with_table: list[str] = []
        without: list[str] = []

        def counting(into: list[str]) -> Any:
            def read(path: str) -> Optional[bytes]:
                into.append(path)
                return _reader(path)
            return read

        symbols, edges = translate_scip_to_hg(
            aardvark_dns_index_bytes(), counting(without), run_id=RUN)
        sites: SiteTable = {}
        symbols_too, edges_too = translate_scip_to_hg(
            aardvark_dns_index_bytes(), counting(with_table), run_id=RUN, sites=sites)
        assert [s.to_dict() for s in symbols] == [s.to_dict() for s in symbols_too]
        assert [e.to_dict() for e in edges] == [e.to_dict() for e in edges_too]
        assert len(with_table) > len(without)

    def test_a_file_that_cannot_be_read_has_no_use_table(self) -> None:
        """Nothing readable: the prelude and the primitives are still named,
        a type that needs a written path is not."""
        table = _table(lambda _path: None)
        doc = "src/server/serve.rs"
        assert table[doc][_token(doc, 171, "contains_key")] == (None,)
        assert table["src/main.rs"][_token("src/main.rs", 68, "unwrap_or")] == _library(
            "std::option::Option", "unwrap_or")


def _occurrence(symbol: str, start: int, end: int, *, definition: bool = False) -> Any:
    return scip_pb2.Occurrence(
        symbol=symbol, symbol_roles=1 if definition else 0, range=[2, start, end],
        **({"enclosing_range": [0, 0, 9, 0]} if definition else {}))


def _one_document(*occurrences: Any, symbols: tuple[str, ...] = ()) -> SiteTable:
    blob = scip_pb2.Index(documents=[scip_pb2.Document(
        relative_path="src/lib.rs", language="rust",
        symbols=[scip_pb2.SymbolInformation(symbol=s) for s in symbols],
        occurrences=list(occurrences),
    )]).SerializeToString()
    sites: SiteTable = {}
    translate_scip_to_hg(blob, lambda _path: None, run_id=RUN, sites=sites)
    return sites


class TestSeveralSymbolsAtOneToken:
    UNWRAP = CORE + "result/impl#[`Result<T, E>`]unwrap()."

    def test_two_symbols_that_are_one_member(self) -> None:
        """A method the trait declares and an impl of it."""
        sites = _one_document(
            _occurrence(CORE + "clone/Clone#clone().", 4, 9),
            _occurrence(CORE + "result/impl#[`Result<T, E>`][Clone]clone().", 4, 9))
        assert sites["src/lib.rs"][(3, 4)] == _library("std::clone::Clone", "clone") * 2

    def test_an_inherent_method_and_a_trait_s_of_one_name_are_two_members(self) -> None:
        sites = _one_document(
            _occurrence(self.UNWRAP, 4, 10),
            _occurrence(CORE + "result/impl#[`Result<T, E>`][Clone]unwrap().", 4, 10))
        assert sites["src/lib.rs"][(3, 4)] == (None, None)

    def test_two_symbols_that_are_two_members(self) -> None:
        sites = _one_document(
            _occurrence(self.UNWRAP, 4, 10),
            _occurrence(CORE + "option/impl#[`Option<T>`]unwrap().", 4, 10))
        assert sites["src/lib.rs"][(3, 4)] == (None, None)

    def test_a_symbol_that_names_no_member(self) -> None:
        """A reference to the type itself beside the call."""
        sites = _one_document(
            _occurrence(self.UNWRAP, 4, 10),
            _occurrence(STD + "collections/hash/map/HashMap#", 4, 10))
        assert sites["src/lib.rs"][(3, 4)] == (None, None)

    def test_a_token_reports_the_line_one_indexed_and_the_column_as_written(self) -> None:
        sites = _one_document(_occurrence(self.UNWRAP, 7, 13))
        assert list(sites["src/lib.rs"]) == [(3, 7)]


def test_a_symbol_of_the_workspace_that_resolves_to_no_record_is_not_a_library_s() -> None:
    """A package's lib, bin and build-script roots share one ``crate/``
    moniker (INV-sipod). A reference from a file in none of those targets
    resolves to no record, and it is the workspace's own: the token says
    nothing, never a library member."""
    crate = "rust-analyzer cargo demo 0.1.0 crate/"

    def root(path: str) -> Any:
        return scip_pb2.Document(
            relative_path=path, language="rust",
            symbols=[scip_pb2.SymbolInformation(symbol=crate)],
            occurrences=[scip_pb2.Occurrence(
                symbol=crate, symbol_roles=1, range=[0, 0, 4], enclosing_range=[0, 0, 9, 0])],
        )

    orphan = scip_pb2.Document(
        relative_path="src/orphan.rs", language="rust",
        occurrences=[scip_pb2.Occurrence(symbol=crate, symbol_roles=0, range=[2, 4, 9])],
    )
    blob = scip_pb2.Index(
        documents=[root("build.rs"), root("src/lib.rs"), root("src/main.rs"), orphan],
    ).SerializeToString()
    sites: SiteTable = {}
    translate_scip_to_hg(blob, lambda _path: None, run_id=RUN, sites=sites)
    assert sites["src/orphan.rs"][(3, 4)] == (None,)


class TestACallTakesItsModule:
    """The syntax analyzer's edges and the backend's site table, through the
    merge pass, on the recorded crate."""

    @pytest.fixture(scope="class")
    def merged(self) -> tuple[list[Edge], list[Edge], Any]:
        root = aardvark_dns_crate_root()
        syntax = analyze_rust(root)
        assert syntax.run is not None
        for symbol in syntax.symbols:
            if Path(symbol.path).is_absolute():
                symbol.path = Path(symbol.path).relative_to(root).as_posix()
            symbol.origin_run_id = symbol.origin_run_id or syntax.run.execution_id
        before = [Edge.from_dict(edge.to_dict()) for edge in syntax.edges]
        sites: SiteTable = {}
        backend_symbols, backend_edges = translate_scip_to_hg(
            aardvark_dns_index_bytes(), _reader, run_id=RUN, sites=sites)
        symbols = list(syntax.symbols) + backend_symbols
        populate_kind_stable_ids(symbols)
        edges = list(syntax.edges) + backend_edges
        report = merge_producer_records(
            symbols, edges,
            [{"execution_id": syntax.run.execution_id, "pass": "rust"},
             {"execution_id": RUN, "pass": "rust_analyzer"}],
            site_references=sites)
        # As the survey does right after the merge: a stub that waited for the
        # backend and that the table did not name is no statement of anyone's.
        drop_stubs_no_backend_named(edges)
        return before, edges, report

    @staticmethod
    def _without_a_module(edges: list[Edge]) -> int:
        return sum(
            1 for edge in edges
            if edge.edge_type == "calls" and not edge.is_resolved
            and edge.dst_ref is None and ":external:" in edge.dst)

    def test_how_many(self, merged: tuple[list[Edge], list[Edge], Any]) -> None:
        before, after, report = merged
        # 276 stubs the syntax arm states with no module, and 151 calls it can
        # say nothing about (a generic name on a receiver it cannot type),
        # written only for the backend to name (``awaits_backend``).
        waiting = sum(1 for e in before if (e.meta or {}).get("awaits_backend"))
        assert waiting == 151
        assert self._without_a_module(before) == 276 + waiting
        # The table names 186 of the first and 149 of the second; the two it
        # does not name are removed, so what stays partial is what was.
        assert report.modules_filled == 186 + 149
        assert self._without_a_module(after) == 276 - 186
        assert not [e for e in after if (e.meta or {}).get("awaits_backend")]

    def test_a_generic_name_on_an_untyped_receiver_is_named_by_the_backend(
        self, merged: tuple[list[Edge], list[Edge], Any],
    ) -> None:
        """``.map(..)`` at src/main.rs:58, on a receiver the syntax arm cannot
        type: withheld with no backend, named with one."""
        before, after, _report = merged
        def at_58(edges: list[Edge]) -> list[Edge]:
            return [e for e in edges if e.edge_type == "calls" and e.line == 58
                    and "main.rs" in e.src and e.dst.endswith(":map:unresolved")]
        (stub,) = at_58(before)
        assert stub.meta is not None and stub.meta["awaits_backend"] is True
        assert stub.dst == "rust:external:0-0:map:unresolved"
        (named,) = at_58(after)
        assert named.dst_ref is not None and named.dst_ref.module_path.startswith("std::")
        assert named.attribution == {"dst_ref": ["rust_analyzer"]}
        assert "awaits_backend" not in (named.meta or {})

    def test_a_completed_edge_stays_the_syntax_analyzer_s(
        self, merged: tuple[list[Edge], list[Edge], Any],
    ) -> None:
        _before, after, _report = merged
        completed = [e for e in after if (e.attribution or {}).get("dst_ref")]
        assert len(completed) == 186 + 149
        assert {tuple(e.attribution["dst_ref"]) for e in completed if e.attribution} == {
            ("rust_analyzer",)}
        assert all(e.origin_run_id != RUN and not e.is_resolved for e in completed)
        assert all(
            e.dst_ref is not None
            and e.dst == f"rust:{e.dst_ref.module_path}:0-0:{e.dst_ref.name}:unresolved"
            for e in completed)

    def test_which_members(self, merged: tuple[list[Edge], list[Edge], Any]) -> None:
        _before, after, _report = merged
        named = Counter(
            (e.dst_ref.module_path, e.dst_ref.name) for e in after
            if (e.attribution or {}).get("dst_ref") and e.dst_ref is not None)
        assert named[("std::collections::HashMap", "contains_key")] == 19
        assert named[("std::result::Result", "Err")] == 23
        assert named[("str", "split")] == 12
        # ``String::with_capacity`` was the stub's name; the owner is the
        # module's part now, as in the analyzer's own module-named calls.
        assert named[("std::string::String", "with_capacity")] == 2
        assert not [name for _module, name in named if "::" in name]
