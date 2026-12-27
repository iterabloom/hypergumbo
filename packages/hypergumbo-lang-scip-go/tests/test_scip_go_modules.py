# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which modules are indexed, and how one module's index is placed in the repository."""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_lang_scip_go.modules import (
    TREE_VERSION,
    ModuleDir,
    place_module,
    repository_modules,
    tree_version,
)

from recorded_scip_go_0_2_10 import sample_module_root, sample_tools_index_bytes

TREE = frozenset({"example.com/m", "example.com/m/tools"})


def _write(root: Path, files: dict) -> Path:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


class TestTheRepositorysModules:
    def test_every_go_mod_is_a_module_shallowest_first_then_by_path(self, tmp_path: Path) -> None:
        repo = _write(tmp_path / "repo", {
            "go.mod": "module example.com/m\n",
            "tools/go.mod": "module example.com/m/tools\n",
            "examples/b/go.mod": "module example.com/m/examples/b\n",
            "examples/a/go.mod": "module example.com/m/examples/a\n",
        })
        root = repo.resolve()
        assert repository_modules(repo) == [
            ModuleDir("example.com/m", root, ""),
            ModuleDir("example.com/m/tools", root / "tools", "tools"),
            ModuleDir("example.com/m/examples/a", root / "examples" / "a", "examples/a"),
            ModuleDir("example.com/m/examples/b", root / "examples" / "b", "examples/b"),
        ]

    def test_a_tree_with_no_go_mod_has_none(self, tmp_path: Path) -> None:
        assert repository_modules(_write(tmp_path / "repo", {"a.go": "package a\n"})) == []

    def test_a_go_mod_with_no_module_line_is_not_one(self, tmp_path: Path) -> None:
        assert repository_modules(_write(tmp_path / "repo", {"go.mod": "go 1.26\n"})) == []

    def test_the_recorded_sample_has_its_two(self) -> None:
        root = sample_module_root().resolve()
        assert repository_modules(sample_module_root()) == [
            ModuleDir("example.com/sample", root, ""),
            ModuleDir("example.com/sample/tools", root / "tools", "tools"),
        ]


class TestOneVersionForTheTreesModules:
    def test_a_symbol_of_a_tree_module_gets_the_tree_version(self) -> None:
        symbol = "scip-go gomod example.com/m v1.4.0 `example.com/m/store`/New()."
        assert tree_version(symbol, TREE) == "scip-go gomod example.com/m 0 `example.com/m/store`/New()."
        assert TREE_VERSION == "0"

    def test_the_longer_module_path_is_its_own_module(self) -> None:
        symbol = "scip-go gomod example.com/m/tools v0.0.0-20260101000000-abcdefabcdef `example.com/m/tools`/main()."
        assert tree_version(symbol, TREE).split(" ")[3] == "0"

    def test_what_is_already_so_and_what_is_outside_stay(self) -> None:
        for symbol in (
            "scip-go gomod example.com/m 0 `example.com/m/store`/New().",
            "scip-go gomod github.com/golang/go/src go1.27.5 os/File#Close().",
            "scip-go gomod example.com/other v1.0.0 `example.com/other`/F().",
            "local 3",
            "scip-python python pkg 1.0 `a.b`/f().",
            "scip-go gomod example.com/m",
        ):
            assert tree_version(symbol, TREE) == symbol

    def test_a_descriptor_with_spaces_is_kept_whole(self) -> None:
        symbol = "scip-go gomod example.com/m v2 `example.com/m/a b`/F()."
        assert tree_version(symbol, TREE) == "scip-go gomod example.com/m 0 `example.com/m/a b`/F()."


def _index(*, version: str = "v1.4.0") -> scip_pb2.Index:
    index = scip_pb2.Index()
    document = index.documents.add()
    document.relative_path = "seed.go"
    own = "scip-go gomod example.com/m/tools 0 `example.com/m/tools`/seed()."
    other = f"scip-go gomod example.com/m {version} `example.com/m/store`/Keeper#"
    info = document.symbols.add()
    info.symbol = own
    info.enclosing_symbol = other
    info.relationships.add().symbol = other
    for symbol in (own, other, "local 0"):
        document.occurrences.add().symbol = symbol
    outside = index.external_symbols.add()
    outside.symbol = other
    return index


class TestPlacingOneModule:
    def test_paths_gain_the_modules_directory(self) -> None:
        placed = scip_pb2.Index()
        placed.ParseFromString(place_module(_index().SerializeToString(), "tools", TREE))
        assert [d.relative_path for d in placed.documents] == ["tools/seed.go"]

    def test_the_root_modules_paths_stay(self) -> None:
        placed = scip_pb2.Index()
        placed.ParseFromString(place_module(_index().SerializeToString(), "", TREE))
        assert [d.relative_path for d in placed.documents] == ["seed.go"]

    def test_every_place_a_symbol_is_written_gets_the_tree_version(self) -> None:
        placed = scip_pb2.Index()
        placed.ParseFromString(place_module(_index().SerializeToString(), "tools", TREE))
        keeper = "scip-go gomod example.com/m 0 `example.com/m/store`/Keeper#"
        [document] = placed.documents
        [info] = document.symbols
        assert info.enclosing_symbol == keeper and [r.symbol for r in info.relationships] == [keeper]
        assert [o.symbol for o in document.occurrences] == [
            "scip-go gomod example.com/m/tools 0 `example.com/m/tools`/seed().", keeper, "local 0"]
        assert [s.symbol for s in placed.external_symbols] == [keeper]

    def test_a_record_with_no_enclosing_symbol_keeps_none(self) -> None:
        index = _index()
        index.documents[0].symbols[0].enclosing_symbol = ""
        placed = scip_pb2.Index()
        placed.ParseFromString(place_module(index.SerializeToString(), "", TREE))
        assert placed.documents[0].symbols[0].enclosing_symbol == ""

    def test_two_placed_indexes_laid_end_to_end_are_one_index(self) -> None:
        tree = frozenset({"example.com/sample", "example.com/sample/tools"})
        joined = (place_module(_index().SerializeToString(), "a", TREE)
                  + place_module(sample_tools_index_bytes(), "tools", tree))
        both = scip_pb2.Index()
        both.ParseFromString(joined)
        assert [d.relative_path for d in both.documents] == ["a/seed.go", "tools/seed.go"]
