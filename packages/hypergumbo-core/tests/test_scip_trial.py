# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--trial-scip-index``: an index no backend reads, added to the built-in map.

The indexes are written as the tools write them: scip-dotnet 0.2.16 and
scip-clang 0.4.3 give no end for a body and no encoding, scip-dotnet calls a
constructor ``.ctor`` and its language ``C#``, scip-clang marks a forward
declaration and names a file as a namespace. The surveys run in process
through the command; the rules the real tools would need many files for are
asked of ``add_trial_index`` with records made here.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/scip/trial.py
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.repo_cache import _get_results_cache_dir
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.trial import add_trial_index
from hypergumbo_core.supplied_index import (
    SuppliedIndexError, cache_token, settle_supplied_indexes, supplied_indexes,
)

_gen: Any = scip_pb2

STORE = """\
namespace Shop
{
    public interface IStore { void Save(string key); }

    public class Store : IStore
    {
        public int Count;
        public Store() { }
        public void Save(string key) { Count = 1; }
    }

    public class Till
    {
        public void Close(IStore store)
        {
            var other = new Store();
            store.Save("day");
            other.Save("day");
        }
    }
}
"""
D = "scip-dotnet nuget . . Shop/"


def _at(source: str, line: int, word: str, nth: int = 0) -> Tuple[int, int, int]:
    """Where the ``nth`` ``word`` of ``line`` (from 1) is, as SCIP counts."""
    text, start = source.split("\n")[line - 1], -1
    for _ in range(nth + 1):
        start = text.index(word, start + 1)
    return line - 1, start, start + len(word)


def _document(path: str, source: str, *places: "Tuple[str, int, str, int] | Tuple[str, int, str, int, int]",
              language: str = "") -> Any:
    """``(symbol, line, word, roles)`` or with which occurrence of the word."""
    document = _gen.Document(relative_path=path, language=language)
    for symbol, line, word, roles, *nth in places:
        document.occurrences.add(symbol=symbol, range=_at(source, line, word, *nth), symbol_roles=roles)
        if roles & 1:
            base = document.symbols.add(symbol=symbol)
            if symbol == f"{D}Store#":
                base.relationships.add(symbol=f"{D}IStore#", is_implementation=True)
    return document


def _index(tool: str, *documents: Any) -> bytes:
    index = _gen.Index(documents=documents)
    index.metadata.tool_info.name, index.metadata.tool_info.version = tool, "9.9"
    return bytes(index.SerializeToString())


def _shop() -> Any:
    return _document(
        "Shop.cs", STORE,
        (D, 1, "Shop", 1),
        (f"{D}IStore#", 3, "IStore", 1), (f"{D}IStore#Save().", 3, "Save", 1),
        (f"{D}IStore#Save().(key)", 3, "key", 1),
        (f"{D}Store#", 5, "Store", 1), (f"{D}IStore#", 5, "IStore", 0),
        (f"{D}Store#Count.", 7, "Count", 1),
        (f"{D}Store#`.ctor`().", 8, "Store", 1),
        (f"{D}Store#Save().", 9, "Save", 1), (f"{D}Store#Count.", 9, "Count", 0),
        (f"{D}Till#", 12, "Till", 1), (f"{D}Till#Close().", 14, "Close", 1),
        ("local 0", 16, "other", 1), (f"{D}Store#`.ctor`().", 16, "Store", 0),
        (f"{D}IStore#Save().", 17, "Save", 0), (f"{D}Store#Save().", 18, "Save", 0),
        language="C#")


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "Shop.cs").write_text(STORE)
    (tmp_path / "shop.scip").write_bytes(_index("scip-dotnet", _shop()))
    return tmp_path / "repo"


def _survey(repo: Path, *options: str) -> Dict[str, Any]:
    out = repo.parent / "map.json"
    assert main(["--backend", "tree-sitter", "survey", str(repo), "--out", str(out), *options]) == 0
    found: Dict[str, Any] = json.loads(out.read_text())
    return found


def _links(behavior_map: Dict[str, Any], *, trial: bool) -> List[Tuple[str, str, str]]:
    name = {node["id"]: node["name"] for node in behavior_map["nodes"]}
    return sorted(
        (name[e["src"]], name[e["dst"]], e["type"]) for e in behavior_map["edges"]
        if ("scip_trial" in e["origin"]) == trial)


class TestTheSurvey:
    def test_it_adds_links_between_the_nodes_that_are_there(
        self, shop: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        plain = _survey(shop)
        capsys.readouterr()
        tried = _survey(shop, "--trial-scip-index", str(shop.parent / "shop.scip"))
        said = capsys.readouterr().err
        assert "hypergumbo: experimental: scip-dotnet 9.9, paths from ." in said
        assert "do not rely on the result" in said
        # No node is there twice, and no link of the built-in analyzer is lost.
        before, after = ({n["id"] for n in m["nodes"]} for m in (plain, tried))
        assert before <= after
        assert all(n["origin"] == ["scip_trial"] for n in tried["nodes"] if n["id"] not in before)
        assert {(e["src"], e["dst"], e["type"]) for e in plain["edges"]} <= {
            (e["src"], e["dst"], e["type"]) for e in tried["edges"]}
        # The interface's method and the class's are told apart, and the
        # constructor is the record the built-in analyzer calls Store.
        calls = {(s, d) for s, d, kind in _links(tried, trial=True) if kind == "calls"}
        assert {("Till.Close", "IStore.Save"), ("Till.Close", "Store.Save")} <= calls
        assert any(s == "Till.Close" and d.endswith("Store") for s, d in calls)
        # Which of the two is an interface, only the built-in analyzer says.
        relations = {(s, d, kind) for s, d, kind in _links(tried, trial=True) + _links(tried, trial=False)}
        assert ("Store", "IStore", "implements") in relations
        assert ("Store", "IStore", "extends") not in relations

    def test_a_run_without_one_needs_no_protobuf(self, shop: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "hypergumbo_core.scip.trial", None)  # importing it now fails
        assert _survey(shop)["nodes"]
        with pytest.raises(AssertionError):  # control: a trial does import it
            _survey(shop, "--trial-scip-index", str(shop.parent / "shop.scip"))

    def test_the_run_says_what_was_read(self, shop: Path) -> None:
        tried = _survey(shop, "--trial-scip-index", str(shop.parent / "shop.scip"))
        (run,) = [run for run in tried["analysis_runs"] if run["pass"] == "scip_trial"]
        assert run["toolchain"]["supplied_index"].startswith("scip-dotnet 9.9, paths from ., sha256 ")
        assert any("experimental" in line for line in run["warnings"])
        assert run["edges_emitted"] > 0
        assert {e["origin_run_id"] for e in tried["edges"] if e["origin"] == ["scip_trial"]} == {run["execution_id"]}

    def test_an_index_given_twice_adds_nothing(self, shop: Path) -> None:
        file = str(shop.parent / "shop.scip")
        again = shop.parent / "again.scip"
        again.write_bytes(_index("scip-dotnet", _shop(), _shop()))
        once, twice, other = (
            _survey(shop, *(part for one in files for part in ("--trial-scip-index", one)))
            for files in ((file,), (file, f".={file}"), (file, str(again))))
        for found in (twice, other):
            assert _links(found, trial=True) == _links(once, trial=True)
            assert [n["id"] for n in found["nodes"]] == [n["id"] for n in once["nodes"]]

    def test_without_the_option_it_is_refused(
        self, shop: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        file = str(shop.parent / "shop.scip")
        assert main(["survey", str(shop), "--scip-index", file]) == 2
        said = capsys.readouterr().err
        assert "was made by 'scip-dotnet', which hypergumbo does not read" in said
        assert "--trial-scip-index" in said

    def test_a_scala_file_of_a_scip_java_index(self, tmp_path: Path) -> None:
        source = "package shop\nclass Cart {\n  def add(): Int = 1\n  def two(): Int = add()\n}\n"
        java = "class Box { void open() { open(); } }\n"
        s = "scip-java maven . . shop/"
        (tmp_path / "repo").mkdir()
        (tmp_path / "repo" / "Cart.scala").write_text(source)
        (tmp_path / "repo" / "Box.java").write_text(java)
        (tmp_path / "x.scip").write_bytes(_index(
            "scip-java",
            _document("Cart.scala", source, (f"{s}Cart#", 2, "Cart", 1), (f"{s}Cart#add().", 3, "add", 1),
                      (f"{s}Cart#two().", 4, "two", 1), (f"{s}Cart#add().", 4, "add", 0)),
            _document("Box.java", java, (f"{s}Box#", 1, "Box", 1))))
        tried = _survey(tmp_path / "repo", "--trial-scip-index", str(tmp_path / "x.scip"))
        assert ("Cart.two", "Cart.add", "calls") in _links(tried, trial=True)
        trial_paths = {n["path"] for n in tried["nodes"] if "scip_trial" in n["origin"]}
        assert "Box.java" not in trial_paths


class TestWhatIsAccepted:
    def test_an_index_a_backend_reads_is_that_backend_s(self, shop: Path) -> None:
        file = shop.parent / "py.scip"
        file.write_bytes(_index("scip-python", _shop()))
        with pytest.raises(SuppliedIndexError, match="give it with --scip-index"):
            settle_supplied_indexes([], shop, trials=[str(file)])

    def test_the_directory_to_give_is_asked_for_by_the_same_option(self, shop: Path) -> None:
        file = shop.parent / "away.scip"
        file.write_bytes(_index("scip-clang", _document("nowhere.c", "int x;\n")))
        with pytest.raises(SuppliedIndexError, match="--trial-scip-index DIR="):
            settle_supplied_indexes([], shop, trials=[str(file)])

    def test_a_cached_survey_without_the_trial_is_another_one(self, shop: Path) -> None:
        settle_supplied_indexes([], shop, trials=[str(shop.parent / "shop.scip")])
        (one,) = supplied_indexes(shop)
        assert one.backend == "scip_trial" and cache_token(shop)
        with_trial = _get_results_cache_dir(shop)
        settle_supplied_indexes([], shop)
        assert not cache_token(shop) and _get_results_cache_dir(shop) != with_trial

    @pytest.mark.parametrize("name, source, span, usable", [
        ("`Näher`", "é Näher\n", (0, 2, 7), True),  # UTF-16 units, as C# counts
        ("`Näher`", "é Näher\n", (0, 3, 9), True),  # bytes, as clang does
        ("Other", "é Näher\n", (0, 2, 7), False),
        ("op_Addition", "operator +\n", (0, 9, 10), True),  # a name no source holds
        ("Finalize", "~Box\n", (0, 1, 4), True),
    ])
    def test_a_position_is_read_as_either_kind_of_tool_counts(
        self, tmp_path: Path, name: str, source: str, span: Tuple[int, int, int], usable: bool,
    ) -> None:
        (tmp_path / "a.cs").write_text(source)
        document = _gen.Document(relative_path="a.cs")
        document.occurrences.add(symbol=f"{D}{name}().", range=span, symbol_roles=1)
        (tmp_path / "x").write_bytes(_index("scip-dotnet", document))
        if usable:
            settle_supplied_indexes([], tmp_path, trials=[str(tmp_path / "x")])
        else:
            with pytest.raises(SuppliedIndexError, match="has changed since"):
                settle_supplied_indexes([], tmp_path, trials=[str(tmp_path / "x")])


def test_a_name_a_macro_writes_is_not_looked_for(tmp_path: Path) -> None:
    (tmp_path / "t.c").write_text("SETUP\nint x;\n")
    document = _document(
        "t.c", "SETUP\nint x;\n", ("cxx . . $ setUp(1).", 1, "SETUP", 1), ("cxx . . $ x.", 2, "x", 1))
    (tmp_path / "x").write_bytes(_index("scip-clang", document))
    with pytest.raises(SuppliedIndexError, match="has changed since"):
        settle_supplied_indexes([], tmp_path, trials=[str(tmp_path / "x")])
    document.occurrences.add(symbol="cxx . . $ `t.c:1:9`#", range=(0, 0, 5))
    (tmp_path / "x").write_bytes(_index("scip-clang", document))
    settle_supplied_indexes([], tmp_path, trials=[str(tmp_path / "x")])


# What scip-clang writes: a header's declaration is a forward definition.
AREA = "int area(int);\nint area(int s) {\n  return side(s);\n}\nint side(int s) { return s; }\n"
C = "cxx . . $ "


def _record(name: str, kind: str, first: int, last: int, *, path: str = "a.c") -> Symbol:
    return Symbol(
        id=f"c:{path}:{first}-{last}:{name}:{kind}", name=name, kind=kind, language="c", path=path,
        span=Span(start_line=first, end_line=last, start_col=0, end_col=99), origin="c", origin_run_id="r")


def _add(
    root: Path, symbols: Sequence[Symbol], *documents: Any, edges: Sequence[Edge] = (),
) -> Tuple[List[Symbol], List[Edge], Dict[str, Any]]:
    """What is there after the trial: every record, every link, and the run."""
    (root / "x.scip").write_bytes(_index("scip-clang", *documents))
    settle_supplied_indexes([], root, trials=[f".={root / 'x.scip'}"])
    all_symbols, all_edges, runs = list(symbols), list(edges), []  # type: ignore[var-annotated]
    add_trial_index(root, all_symbols, all_edges, runs)
    return all_symbols, all_edges, runs[0]


class TestThePairing:
    @pytest.fixture
    def root(self, tmp_path: Path) -> Path:
        (tmp_path / "a.c").write_text(AREA)
        return tmp_path

    def _document(self) -> Any:
        return _document(
            "a.c", AREA, (f"{C}`<file>/a.c`/", 1, "int", 1), (f"{C}area(1).", 1, "area", 0x40),
            (f"{C}area(1).", 2, "area", 1), (f"{C}side(1).", 3, "side", 0), (f"{C}side(1).", 5, "side", 1),
            language="CPP")

    def test_nothing_happens_when_none_was_given(self, root: Path) -> None:
        settle_supplied_indexes([], root)
        runs: List[Dict[str, Any]] = []
        add_trial_index(root, [], [], runs)
        assert runs == []

    def test_a_body_is_as_long_as_the_built_in_record_says(self, root: Path) -> None:
        there = [_record("area", "function", 2, 4), _record("side", "function", 5, 5)]
        symbols, edges, run = _add(root, there, self._document())
        assert symbols == there and run["nodes_emitted"] == 0
        assert [(e.src, e.dst, e.edge_type, e.origin) for e in edges] == [
            (there[0].id, there[1].id, "calls", ["scip_trial"])]

    def test_a_file_described_twice_is_read_once(self, root: Path) -> None:
        there = [_record("area", "function", 2, 4), _record("side", "function", 5, 5)]
        once, twice = (_add(root, there, *[self._document()] * times)[1] for times in (1, 2))
        assert [(e.src, e.dst) for e in once] == [(e.src, e.dst) for e in twice] != []

    def test_a_link_the_map_holds_is_not_added_and_says_both_found_it(self, root: Path) -> None:
        there = [_record("area", "function", 2, 4), _record("side", "function", 5, 5)]
        known = Edge.create(
            src=there[0].id, dst=there[1].id, edge_type="calls", line=3, origin="c", origin_run_id="r")
        _symbols, edges, run = _add(root, there, self._document(), edges=[known])
        assert edges == [known] and known.origin == ["c", "scip_trial"] and run["edges_emitted"] == 0

    def test_what_the_map_does_not_hold_becomes_a_node(self, root: Path) -> None:
        symbols, edges, run = _add(root, [_record("area", "function", 2, 4)], self._document())
        (added,) = symbols[1:]
        assert (added.name, added.language, added.origin) == ("side", "c", ["scip_trial"])
        assert [e.dst for e in edges] == [added.id] and run["nodes_emitted"] == 1

    def test_without_a_built_in_record_no_call_is_credited(self, root: Path) -> None:
        symbols, edges, _run = _add(root, [], self._document())
        assert sorted(s.name for s in symbols) == ["area", "side"] and edges == []

    @pytest.mark.parametrize("decoy", [
        _record("area", "struct", 2, 4),  # a type is not a function
        _record("other", "function", 2, 4),
        _record("area", "function", 5, 5),
        _record("area", "function", 2, 4, path="b.c"),
    ])
    def test_another_record_is_not_taken_for_it(self, root: Path, decoy: Symbol) -> None:
        symbols, _edges, _run = _add(root, [decoy], self._document())
        assert "area" in [s.name for s in symbols[1:]]

    def test_a_type_does_not_call_the_members_it_declares(self, root: Path) -> None:
        source = "class Box {\n  int area();\n};\nint Box::area() { return 1; }\n"
        (root / "b.c").write_text(source)
        document = _document(
            "b.c", source, (f"{C}Box#", 1, "Box", 1), (f"{C}Box#area(1).", 2, "area", 0),
            (f"{C}Box#area(1).", 4, "area", 1))
        there = [_record("Box", "class", 1, 3, path="b.c"), _record("area", "method", 4, 4, path="b.c")]
        assert _add(root, there, document)[1] == []

    def test_two_records_of_one_size_are_not_chosen_between(self, root: Path) -> None:
        pair = [_record("area", "function", 2, 4), _record("area", "method", 2, 4)]
        symbols, _edges, _run = _add(root, pair, self._document())
        assert sorted(s.name for s in symbols[2:]) == ["area", "side"]

    def test_two_definitions_do_not_share_a_record(self, root: Path) -> None:
        source = "int x;\nint x;\n"
        (root / "b.c").write_text(source)
        document = _document("b.c", source, (f"{C}x.", 1, "x", 1), (f"{C}y/x.", 2, "x", 1))
        symbols, _edges, _run = _add(root, [_record("x", "variable", 1, 2, path="b.c")], document)
        assert len(symbols) == 3

    def test_a_node_is_not_added_under_an_id_the_map_has(self, root: Path) -> None:
        source = "int x; int x;\n"
        (root / "b.c").write_text(source)
        document = _document("b.c", source, (f"{C}x.", 1, "x", 1), (f"{C}y/x.", 1, "x", 1, 1))
        there = [_record("x", "variable", 1, 1, path="b.c")]
        assert _add(root, there, document)[0] == there

    def test_a_malformed_symbol_and_a_name_two_files_define(
        self, root: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        documents = [self._document()]
        for name in ("b.c", "c.c"):
            (root / name).write_text("int twice;\n")
            documents.append(_document(name, "int twice;\n", (f"{C}twice.", 1, "twice", 1)))
        documents[0].occurrences.add(symbol="bad", range=(0, 0, 3), symbol_roles=1)
        documents[0].occurrences.add(symbol=f"{C}twice.", range=(2, 2, 8))
        symbols, edges, run = _add(root, [_record("area", "function", 2, 4)], *documents)
        assert [s.name for s in symbols[1:]].count("twice") == 2
        assert [e for e in edges if e.dst.endswith("twice:variable")] == []
        assert any("names several records" in line for line in run["warnings"])
        assert "names several records" in capsys.readouterr().err
