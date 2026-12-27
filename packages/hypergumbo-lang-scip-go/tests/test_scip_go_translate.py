# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scip-go translation: what it prepares in the index and what comes out."""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from hypergumbo_core.ir import ExternalRef
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.index import symbol_information_kind_values
from hypergumbo_lang_scip_go.modules import place_module
from hypergumbo_lang_scip_go.translate import (
    DROPPED_KINDS,
    _external_ref,
    _type_owner,
    called_outside_members,
    declare_called_members,
    declare_interface_methods,
    translate_scip_go_to_hg,
)

from recorded_scip_go_0_2_10 import (
    SAMPLE_MODULE_PATHS,
    sample_module_index_bytes,
    sample_module_root,
    sample_tools_index_bytes,
)

KINDS = symbol_information_kind_values()
STD = "scip-go gomod github.com/golang/go/src go1.27.5 "
OWN = "scip-go gomod example.com/m 0 `example.com/m`/"
WRITE = STD + "io/Writer#Write."
NAME = STD + "os/File#name."
CLOSE = STD + "os/File#Close()."


def _document(index: scip_pb2.Index, path: str, *, encoding: int = 1) -> scip_pb2.Document:
    document = index.documents.add()
    document.relative_path = path
    document.language = "go"
    document.position_encoding = encoding
    return document


def _define(document: scip_pb2.Document, symbol: str, kind: str, line: int, extent: Sequence[int]) -> None:
    info = document.symbols.add()
    info.symbol = symbol
    info.kind = KINDS[kind]
    occurrence = document.occurrences.add()
    occurrence.symbol = symbol
    occurrence.symbol_roles = 1
    occurrence.range.extend([line, 5, 9])
    occurrence.enclosing_range.extend(extent)


def _refer(document: scip_pb2.Document, symbol: str, line: int, start: int, end: int) -> None:
    occurrence = document.occurrences.add()
    occurrence.symbol = symbol
    occurrence.range.extend([line, start, end])


def _reader(files: Dict[str, bytes]):
    return lambda path: files.get(path)


class TestAnInterfacesMethodsAreMethods:
    def test_a_method_specification_becomes_an_abstract_method(self) -> None:
        index = scip_pb2.Index()
        document = _document(index, "a.go")
        _define(document, OWN + "Keeper#Put.", "MethodSpecification", 3, [3, 1, 3, 20])
        _define(document, OWN + "Store#Put().", "Method", 9, [9, 0, 11, 1])
        declare_interface_methods(index)
        assert [info.kind for info in document.symbols] == [KINDS["AbstractMethod"], KINDS["Method"]]


class TestWhichOutsideMembersTheSourceCalls:
    SOURCE = b"package a\n\nfunc use(w io.Writer, f *os.File) {\n\tw.Write (p)\n\t_ = f.name\n\tf.Close()\n}\n"

    def _index(self, *, encoding: int = 1) -> scip_pb2.Index:
        index = scip_pb2.Index()
        document = _document(index, "a.go", encoding=encoding)
        _define(document, OWN + "use().", "Function", 2, [2, 0, 6, 1])
        _refer(document, WRITE, 3, 3, 8)
        _refer(document, NAME, 4, 7, 11)
        _refer(document, CLOSE, 5, 3, 8)
        _refer(document, "local 0", 3, 1, 2)
        return index

    def test_a_member_followed_by_a_parenthesis_is_called(self) -> None:
        assert called_outside_members(self._index(), _reader({"a.go": self.SOURCE})) == {WRITE}

    def test_without_the_source_none_is(self) -> None:
        assert called_outside_members(self._index(), None) == set()
        assert called_outside_members(self._index(), _reader({})) == set()

    def test_a_document_whose_columns_are_not_bytes_adds_nothing(self) -> None:
        utf16 = scip_pb2.PositionEncoding.Value("UTF16CodeUnitOffsetFromLineStart")
        assert called_outside_members(self._index(encoding=utf16), _reader({"a.go": self.SOURCE})) == set()

    def test_an_unset_encoding_is_bytes(self) -> None:
        assert called_outside_members(self._index(encoding=0), _reader({"a.go": self.SOURCE})) == {WRITE}

    def test_a_member_the_index_defines_is_not_an_outside_one(self) -> None:
        index = scip_pb2.Index()
        document = _document(index, "a.go")
        field = OWN + "Store#hook."
        _define(document, field, "Field", 1, [1, 1, 1, 20])
        _define(document, OWN + "use().", "Function", 2, [2, 0, 6, 1])
        _refer(document, field, 3, 3, 8)
        assert called_outside_members(index, _reader({"a.go": self.SOURCE})) == set()

    def test_a_position_the_file_does_not_have_is_passed_over(self) -> None:
        index = scip_pb2.Index()
        document = _document(index, "a.go")
        _refer(document, WRITE, 400, 3, 8)
        document.occurrences.add().symbol = WRITE  # no position at all
        _refer(document, "not a scip symbol#x.", 3, 3, 8)
        assert called_outside_members(index, _reader({"a.go": self.SOURCE})) == set()

    def test_once_called_a_member_is_not_looked_at_again(self) -> None:
        index = self._index()
        _refer(index.documents[0], WRITE, 4, 7, 11)  # a use that is no call
        assert called_outside_members(index, _reader({"a.go": self.SOURCE})) == {WRITE}


class TestDeclaringTheCalledMembers:
    def test_each_gets_a_record_among_the_outside_symbols(self) -> None:
        index = scip_pb2.Index()
        declare_called_members(index, {WRITE})
        assert [(info.symbol, info.kind) for info in index.external_symbols] == [(WRITE, KINDS["AbstractMethod"])]

    def test_a_record_already_there_gains_the_kind_it_lacked_and_keeps_one_it_had(self) -> None:
        index = scip_pb2.Index()
        index.external_symbols.add().symbol = WRITE
        declared = index.external_symbols.add()
        declared.symbol, declared.kind = NAME, KINDS["Method"]
        declare_called_members(index, {WRITE, NAME})
        assert [(info.symbol, info.kind) for info in index.external_symbols] == [
            (WRITE, KINDS["AbstractMethod"]), (NAME, KINDS["Method"])]


class TestWhatAnOutsideCalleeIs:
    def test_a_method_keeps_the_import_path_and_the_type(self) -> None:
        assert _external_ref(STD + "`os/exec`/Cmd#Run().", set()) == (
            ExternalRef(lang="go", module_path="os/exec.Cmd", name="Run"), "method", "os/exec")

    def test_a_function_keeps_the_import_path(self) -> None:
        assert _external_ref(STD + "strings/ToUpper().", set()) == (
            ExternalRef(lang="go", module_path="strings", name="ToUpper"), "function", None)

    def test_a_member_written_like_a_field_is_one_only_when_called(self) -> None:
        assert _external_ref(WRITE, set()) is None
        assert _external_ref(WRITE, {WRITE}) == (
            ExternalRef(lang="go", module_path="io.Writer", name="Write"), "method", "io")

    def test_what_is_no_callable_is_none(self) -> None:
        assert _external_ref(STD + "os/Stdout.", set()) is None  # a package variable
        assert _external_ref(STD + "os/File#", set()) is None  # a type
        assert _external_ref("not a scip symbol", set()) is None
        assert _external_ref("local 3", set()) is None  # a local names no package
        assert _external_ref("scip-go gomod m v F().", set()) is None  # nothing says where it is declared

    def test_the_owner_is_the_package_of_a_type_and_nothing_else(self) -> None:
        from hypergumbo_core.scip.descriptor import parse_scip_symbol

        def slot(symbol: str):
            return parse_scip_symbol(STD + symbol).descriptors[:-1]

        assert _type_owner(slot("`net/http`/Client#Do().")) == "net/http"
        assert _type_owner(slot("fmt/Println().")) is None
        assert _type_owner(slot("Client#Do().")) is None
        assert _type_owner(slot("`net/http`/internal/Client#Do().")) is None


def _joined() -> bytes:
    return (place_module(sample_module_index_bytes(), "", SAMPLE_MODULE_PATHS)
            + place_module(sample_tools_index_bytes(), "tools", SAMPLE_MODULE_PATHS))


def _read(path: str) -> Optional[bytes]:
    target = sample_module_root() / path
    return target.read_bytes() if target.is_file() else None


#: Every call edge the translation makes of the recording, as
#: (caller file, caller, line, destination).
SAMPLE_CALLS = [
    ("cmd/app/main.go", "main", 20, "go:store/store.go:30-30:New:function"),
    ("cmd/app/main.go", "main", 21, "go:cmd/app/main.go:27-27:run:function"),
    ("cmd/app/main.go", "main", 23, "go:store/store.go:35-35:Put:method"),
    ("cmd/app/main.go", "main", 24, "go:bytes.Buffer:0-0:String:unresolved"),
    ("cmd/app/main.go", "main", 24, "go:os.File:0-0:WriteString:unresolved"),
    ("cmd/app/main.go", "run", 29, "go:store/store.go:18-18:Put:method"),
    ("cmd/app/main.go", "run", 29, "go:strings:0-0:ToUpper:unresolved"),
    ("cmd/app/main.go", "run", 31, "go:os:0-0:Open:unresolved"),
    ("cmd/app/main.go", "run", 33, "go:fmt:0-0:Println:unresolved"),
    ("cmd/app/main.go", "run", 36, "go:os.File:0-0:Close:unresolved"),
    ("store/store.go", "Get", 45, "go:sync.Mutex:0-0:Lock:unresolved"),
    ("store/store.go", "Get", 46, "go:sync.Mutex:0-0:Unlock:unresolved"),
    ("store/store.go", "Put", 36, "go:sync.Mutex:0-0:Lock:unresolved"),
    ("store/store.go", "Put", 37, "go:sync.Mutex:0-0:Unlock:unresolved"),
    ("store/store.go", "Put", 40, "go:store/store.go:51-51:log:method"),
    ("store/store.go", "log", 52, "go:fmt:0-0:Fprintf:unresolved"),
    ("store/store.go", "log", 53, "go:io.Writer:0-0:Write:unresolved"),
    ("store/store_test.go", "TestPut", 10, "go:store/store.go:30-30:New:function"),
    ("store/store_test.go", "TestPut", 11, "go:store/store.go:35-35:Put:method"),
    ("store/store_test.go", "TestPut", 12, "go:store/store.go:44-44:Get:method"),
    ("store/store_test.go", "TestPut", 13, "go:testing.common:0-0:Fatalf:unresolved"),
    ("store/store_test.go", "TestPut", 15, "go:bytes.Buffer:0-0:Len:unresolved"),
    ("store/store_test.go", "TestPut", 16, "go:testing.common:0-0:Fatal:unresolved"),
    ("tools/seed.go", "main", 11, "go:store/store.go:30-30:New:function"),
    ("tools/seed.go", "main", 12, "go:tools/seed.go:15-15:seed:function"),
    ("tools/seed.go", "seed", 16, "go:store/store.go:18-18:Put:method"),
]


def _calls(edges) -> List[tuple]:
    return sorted(
        (edge.src.split(":")[1], edge.src.split(":")[-2], edge.line, edge.dst)
        for edge in edges if edge.edge_type == "calls"
    )


class TestTheRecordedSample:
    def test_the_symbols_are_the_declarations_and_no_package(self) -> None:
        symbols, _edges = translate_scip_go_to_hg(_joined(), run_id="scip-run", read_source=_read)
        kinds: Dict[str, int] = {}
        for symbol in symbols:
            kinds[symbol.kind] = kinds.get(symbol.kind, 0) + 1
        assert kinds == {"function": 6, "method": 5, "field": 5, "struct": 2,
                         "interface": 1, "variable": 1, "constant": 1}
        assert DROPPED_KINDS == {"package"}
        assert {symbol.origin_run_id for symbol in symbols} == {"scip-run"}
        # The two methods the interface lists are methods, by their own name.
        assert sorted(s.name for s in symbols if s.kind == "method" and s.span.start_line in (18, 19)) == ["Get", "Put"]
        assert {symbol.path for symbol in symbols} == {
            "cmd/app/main.go", "store/store.go", "store/store_test.go", "tools/seed.go"}

    def test_every_call_and_where_it_goes(self) -> None:
        _symbols, edges = translate_scip_go_to_hg(_joined(), run_id="scip-run", read_source=_read)
        assert _calls(edges) == sorted(SAMPLE_CALLS)
        assert {edge.origin_run_id for edge in edges} == {"scip-run"}

    def test_an_outside_callee_is_unresolved_and_says_what_it_is_declared_on(self) -> None:
        _symbols, edges = translate_scip_go_to_hg(_joined(), run_id="scip-run", read_source=_read)
        by_dst = {edge.dst: edge for edge in edges if edge.dst_ref is not None}
        close = by_dst["go:os.File:0-0:Close:unresolved"]
        assert close.is_resolved is False
        assert close.dst_ref == ExternalRef(lang="go", module_path="os.File", name="Close")
        assert (close.meta["call_construct"], close.meta["slot_type_owner"]) == ("method", "os")
        upper = by_dst["go:strings:0-0:ToUpper:unresolved"]
        assert upper.meta["call_construct"] == "function" and "slot_type_owner" not in upper.meta
        written = by_dst["go:io.Writer:0-0:Write:unresolved"]
        assert (written.meta["call_construct"], written.meta["slot_type_owner"]) == ("method", "io")
        assert all(edge.edge_type == "calls" for edge in by_dst.values())

    def test_a_call_through_an_interface_of_the_tree_is_a_call_of_its_method(self) -> None:
        symbols, edges = translate_scip_go_to_hg(_joined(), run_id="scip-run", read_source=_read)
        [listed] = [s for s in symbols if s.path == "store/store.go" and s.span.start_line == 18]
        through = [edge for edge in edges if edge.edge_type == "calls" and edge.dst == listed.id]
        assert sorted((edge.src.split(":")[1], edge.line) for edge in through) == [
            ("cmd/app/main.go", 29), ("tools/seed.go", 16)]
        assert all(edge.is_resolved for edge in through)

    def test_the_two_modules_meet_on_one_symbol(self) -> None:
        """``tools/seed.go`` calls ``store.New`` of the root module: the edge
        ends at the root module's own record, not at an outside name."""
        _symbols, edges = translate_scip_go_to_hg(_joined(), run_id="scip-run", read_source=_read)
        from_tools = [edge for edge in edges if edge.src.startswith("go:tools/") and edge.edge_type == "calls"]
        assert {edge.dst.split(":")[1] for edge in from_tools} == {"store/store.go", "tools/seed.go"}

    def test_without_the_source_the_outside_interface_call_is_not_one(self) -> None:
        _symbols, edges = translate_scip_go_to_hg(_joined(), run_id="scip-run")
        assert _calls(edges) == sorted(
            call for call in SAMPLE_CALLS if call[3] != "go:io.Writer:0-0:Write:unresolved")

    def test_what_a_type_satisfies_is_an_implements_edge_in_the_tree(self) -> None:
        _symbols, edges = translate_scip_go_to_hg(_joined(), run_id="scip-run", read_source=_read)
        implements = sorted((e.src.split(":")[-2], e.dst.split(":")[-2]) for e in edges if e.edge_type == "implements")
        assert implements == [("Get", "Get"), ("Put", "Put"), ("Store", "Keeper"), ("named", "Keeper")]


class TestEdgesThatAreDropped:
    def _index(self) -> scip_pb2.Index:
        index = scip_pb2.Index()
        document = _document(index, "a.go")
        _define(document, OWN + "T#", "Struct", 1, [1, 0, 1, 20])
        _define(document, OWN + "T#Write().", "Method", 3, [3, 0, 5, 1])
        _refer(document, WRITE, 4, 3, 8)
        document.symbols[1].relationships.add(symbol=WRITE, is_implementation=True)
        return index

    def test_satisfying_an_outside_interface_leaves_no_edge_and_the_call_stays(self) -> None:
        source = b"package a\ntype T struct{}\n\nfunc (t T) Write(p []byte) {\n\tw.Write(p)\n}\n"
        symbols, edges = translate_scip_go_to_hg(
            self._index().SerializeToString(), run_id="r", read_source=_reader({"a.go": source}))
        assert sorted(symbol.name for symbol in symbols) == ["T", "Write"]
        assert [(edge.edge_type, edge.dst) for edge in edges] == [("calls", "go:io.Writer:0-0:Write:unresolved")]

    def test_an_endpoint_naming_several_records_is_refused_and_said_once(self) -> None:
        index = scip_pb2.Index()
        twice = OWN + "init()."
        for path in ("a.go", "b.go"):
            _define(_document(index, path), twice, "Function", 1, [1, 0, 2, 1])
        caller = _document(index, "c.go")
        _define(caller, OWN + "use().", "Function", 1, [1, 0, 3, 1])
        _refer(caller, twice, 2, 1, 5)
        logged: List[str] = []
        _symbols, edges = translate_scip_go_to_hg(index.SerializeToString(), run_id="r", log=logged.append)
        assert [edge for edge in edges if edge.edge_type == "calls"] == []
        assert len(logged) == 1 and "names several records" in logged[0]
        # With nobody listening the refusal is the same and nothing is raised.
        _symbols, quiet = translate_scip_go_to_hg(index.SerializeToString(), run_id="r")
        assert [edge for edge in quiet if edge.edge_type == "calls"] == []
