# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--scip-index``: reading, checking and placing an index somebody already made.

The indexes here are built message by message, so each rule has its own case
and its own negative control. That the five producers' recorded indexes give
the graph of the backend's own run is shown in each backend's package
(``test_*_supplied_index.py``), and with it that no recorded document is
mistaken for a stale one.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/supplied_index.py
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, List, Optional, Sequence, Tuple

import pytest

from hypergumbo_core import backend_presence, supplied_index
from hypergumbo_core.backend_consent import BackendConsentNeeded, settle_code_running_backends
from hypergumbo_core.backend_selection import resolved_backend_set
from hypergumbo_core.cli import main
from hypergumbo_core.commands import taint_coverage
from hypergumbo_core.ir import AnalysisRun
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core import partial_install_warnings
from hypergumbo_core.profile import RepoProfile, LanguageStats
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.sketch_embeddings import _get_results_cache_dir
from hypergumbo_core.supplied_index import (
    PRODUCERS,
    SUPPLIED_INDEX_ENV_VAR,
    SuppliedIndexError,
    cache_token,
    settle_supplied_indexes,
    supplied_backends,
    supplied_indexes,
    take_supplied_index,
)
from hypergumbo_core.user_config import ConfigError, load_layered_config

_gen: Any = scip_pb2
SOURCE = "def area(side):\n    return side\n"
Definition = Tuple[str, Sequence[int]]


def _symbol(descriptors: str) -> str:
    return f"scip-python python pkg 0 {descriptors}"


AREA: Definition = (_symbol("shapes/area()."), (0, 4, 8))


def _document(path: str, *definitions: Definition, encoding: int = 0) -> Any:
    document = _gen.Document(relative_path=path, position_encoding=encoding)
    for symbol, span in definitions or (AREA,):
        document.occurrences.add(symbol=symbol, range=span, symbol_roles=1)
    return document


def _index(
    *documents: Any, tool: str = "scip-python", project_root: str = "file:///build/agent/secret",
) -> bytes:
    index = _gen.Index(documents=documents)
    index.metadata.tool_info.name = tool
    index.metadata.tool_info.version = "9.9"
    index.metadata.project_root = project_root
    return bytes(index.SerializeToString())


@pytest.fixture(autouse=True)
def _every_backend_s_package_is_here(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_presence, "has_package", lambda _name: True)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A repository with one file under ``src`` and one under ``lib``."""
    for name in ("src/shapes.py", "lib/shapes.py"):
        path = tmp_path / "repo" / name
        path.parent.mkdir(parents=True)
        path.write_text(SOURCE)
    return tmp_path / "repo"


@pytest.fixture
def given(tmp_path: Path) -> Callable[..., str]:
    """Write an index outside the repository and say where it is."""
    def write(data: bytes, name: str = "index.scip") -> str:
        (tmp_path / name).write_bytes(data)
        return str(tmp_path / name)

    return write


def _take(
    root: Path, *options: str, backend: str = "scip_python",
) -> Tuple[List[str], List[str], AnalysisRun]:
    """(the paths the backend is handed, what was logged, the run)."""
    settle_supplied_indexes(options, root)
    logged: List[str] = []
    run = AnalysisRun.create(pass_id=backend, version="1")
    data = take_supplied_index(backend, root, run=run, log=logged.append)
    assert data is not None
    index = _gen.Index.FromString(data)
    return [document.relative_path for document in index.documents], logged, run


def _refused(root: Path, *options: str) -> str:
    with pytest.raises(SuppliedIndexError) as refusal:
        settle_supplied_indexes(options, root)
    assert SUPPLIED_INDEX_ENV_VAR not in os.environ and "\n" not in str(refusal.value)
    return str(refusal.value)


class TestWhereThePathsStart:
    def test_from_the_root_for_an_index_kept_outside(self, root: Path, given: Any) -> None:
        paths, logged, _ = _take(root, given(_index(_document("src/shapes.py"))))
        assert (paths, logged) == (["src/shapes.py"], [])

    def test_from_the_directory_that_holds_the_index_inside(self, root: Path) -> None:
        (root / "src" / "index.scip").write_bytes(_index(_document("shapes.py")))
        assert _take(root, str(root / "src" / "index.scip"))[0] == ["src/shapes.py"]

    def test_from_the_directory_given(self, root: Path, given: Any) -> None:
        file = given(_index(_document("shapes.py")))
        assert _take(root, f"lib={file}")[0] == ["lib/shapes.py"]
        # Whatever holds the index: a given directory is not second-guessed.
        (root / "src" / "index.scip").write_bytes(_index(_document("lib/shapes.py")))
        assert _take(root, f".={root}/src/index.scip")[0] == ["lib/shapes.py"]

    def test_nothing_looks_for_a_directory_that_fits(self, root: Path, given: Any) -> None:
        said = _refused(root, given(_index(_document("shapes.py"))))
        assert said.startswith("no file that ") and f". (from {root})" in said
        assert "--scip-index DIR=" in said

    def test_a_file_name_with_an_equals_sign(self, root: Path, given: Any) -> None:
        file = given(_index(_document("src/shapes.py")), "a=b.scip")
        assert _take(root, f".={file}")[0] == ["src/shapes.py"]

    def test_a_relative_file_is_read_from_the_working_directory(
        self, root: Path, given: Any, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        given(_index(_document("src/shapes.py")))
        monkeypatch.chdir(root.parent)
        settle_supplied_indexes(["index.scip"], root)
        monkeypatch.chdir("/")
        assert supplied_indexes(root)[0].file == str(root.parent / "index.scip")


class TestRefusals:
    def test_a_file_that_is_not_there(self, root: Path) -> None:
        assert "No such file" in _refused(root, "gone.scip")

    def test_a_directory(self, root: Path) -> None:
        assert "cannot read" in _refused(root, str(root))

    @pytest.mark.parametrize("data", [
        b"", b"not an index at all", _gen.Index(documents=[_document("src/shapes.py")]).SerializeToString(),
    ])
    def test_a_file_that_is_no_index(self, root: Path, given: Any, data: bytes) -> None:
        assert "is not a SCIP index" in _refused(root, given(data))

    def test_a_producer_no_backend_reads(self, root: Path, given: Any) -> None:
        said = _refused(root, given(_index(_document("src/shapes.py"), tool="scip-\x1b[31mruby")))
        assert "scip-?[31mruby" in said and "\x1b" not in said.replace("\\x1b", "")
        assert all(name in said for name in PRODUCERS)

    def test_a_backend_whose_package_is_not_installed(
        self, root: Path, given: Any, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(backend_presence, "has_package", lambda name: name != "scip-python")
        said = _refused(root, given(_index(_document("src/shapes.py"))))
        assert "hypergumbo install-backend scip-python" in said

    @pytest.mark.parametrize("directory", ["..", "/", "src/../.."])
    def test_a_directory_outside_the_repository(self, root: Path, given: Any, directory: str) -> None:
        file = given(_index(_document("src/shapes.py")))
        assert "is not a directory inside" in _refused(root, f"{directory}={file}")

    def test_an_index_that_is_stale_throughout(self, root: Path, given: Any) -> None:
        file = given(_index(_document("src/shapes.py"), _document("src/gone.py")))
        (root / "src" / "shapes.py").write_text("\n" + SOURCE)
        said = _refused(root, file)
        assert "has changed since the index was made" in said and "no file that" not in said

    def test_the_first_bad_index_of_several_stops_the_run(self, root: Path, given: Any) -> None:
        assert "gone.scip" in _refused(root, given(_index(_document("src/shapes.py"))), "gone.scip")


class TestWhichDocumentsAreUsed:
    def test_the_others_are_counted_and_three_are_named(self, root: Path, given: Any) -> None:
        (root / "lib" / "shapes.py").write_text("\n" + SOURCE)
        paths, (warning,), _ = _take(root, given(_index(
            _document("src/shapes.py"), _document("lib/shapes.py"),
            *(_document(f"src/gone{n}.py") for n in range(3)))))
        assert paths == ["src/shapes.py"]
        assert warning.startswith("4 of the 5 files that the index supplied for scip-python describes")
        assert "1 changed since the index was made, 3 not in the repository" in warning
        assert "): lib/shapes.py, src/gone0.py, src/gone1.py, ..." in warning

    @pytest.mark.parametrize("path", [
        "/home/builder/secret/x.py", "../secret/x.py", "src/../../secret/x.py", "C:\\secret\\x.py", "link/x.py",
    ])
    def test_a_path_that_leaves_the_repository(self, root: Path, given: Any, path: str) -> None:
        outside = root.parent / "secret"
        outside.mkdir()
        (outside / "x.py").write_text(SOURCE)
        (root / "link").symlink_to(outside)
        paths, (warning,), _ = _take(root, given(_index(_document("src/shapes.py"), _document(path))))
        assert paths == ["src/shapes.py"]
        assert "1 outside the repository): x.py." in warning and "secret" not in warning

    def test_a_path_out_of_the_directory_and_into_the_repository(self, root: Path, given: Any) -> None:
        file = given(_index(_document("../lib/shapes.py")))
        assert _take(root, f"src={file}")[0] == ["lib/shapes.py"]

    @pytest.mark.parametrize("path", ["", "src", "src/\0.py", "pipe"])
    def test_a_path_that_is_no_file(self, root: Path, given: Any, path: str) -> None:
        os.mkfifo(root / "pipe")
        paths, (warning,), _ = _take(root, given(_index(_document("src/shapes.py"), _document(path))))
        assert paths == ["src/shapes.py"] and "1 not in the repository" in warning
        assert warning.isprintable()

    def test_two_copies_of_one_file_within_an_index_are_the_backend_s_to_settle(
        self, root: Path, given: Any,
    ) -> None:
        twice = _index(_document("src/shapes.py"), _document("src/shapes.py"))
        assert _take(root, given(twice)) [0] == ["src/shapes.py", "src/shapes.py"]


#: What a source line says, a definition's symbol, its place, its local name:
#: each is how some producer describes unchanged source.
READS_RIGHT = [
    ("def area(side):", "a/area().", (0, 4, 8), ""),
    ("def area(side):", "a/area().", (0, 4, 0, 8), ""),
    ("constructor() {", "a/Box#`<constructor>`().", (0, 0, 11), ""),
    ("get size() {", "a/Box#`<get>size`().", (0, 4, 8), ""),
    ("set size(n) {", "a/Box#`<set>size`().", (0, 4, 8), ""),
    ("fn r#async() {", "a/`r#async`().", (0, 3, 10), ""),
    ("fun `a name`() {", "a/`a name`().", (0, 4, 12), ""),
    ('"quoted-key": 1', "a/`quoted-key`.", (0, 0, 12), ""),
    ("  get() = 1", "a/Box#getSize().", (0, 2, 5), ""),
    ("data class Box(val n: Int)", "a/Box#copy().", (0, 14, 26), ""),
    ("x = 1", "local 3", (0, 0, 1), "x"),
    # Not written in the source, so not compared with it.
    ("class Box {", "a/Box#`<init>`().", (0, 6, 9), ""),
    ("package a", "a/", (0, 8, 9), ""),
    ("anything", "a/__init__:", (0, 0, 8), ""),
    ("{ it + 1 }", "local 3", (0, 0, 10), "it"),
    ("object : Box", "local 3", (0, 0, 6), "<anonymous>"),
    ("anything", "local 3", (0, 0, 8), ""),
    ("anything", "a/area().", (0, 2, 2), ""),
    ("anything", "a/area().", (0, 2, 3, 2), ""),
    ("anything", "a/area().", (), ""),
    ("anything", "no descriptor", (0, 0, 8), ""),
]

#: The same, of source that is not what the index describes.
READS_WRONG = [
    ("def volume(side):", "a/area().", (0, 4, 8), ""),
    ("def areas(side):", "a/area().", (0, 4, 9), ""),
    ("build() {", "a/Box#`<constructor>`().", (0, 0, 5), ""),
    ("get length() {", "a/Box#`<get>size`().", (0, 4, 10), ""),
    ("data class Box(val n: Int)", "a/Box#getN().", (0, 14, 26), ""),
    ("data class Box(val n: Int)", "a/Box#copy().", (0, 5, 10), ""),
    ("y = 1", "local 3", (0, 0, 1), "x"),
    ("def area(side):", "a/area().", (7, 4, 8), ""),
    ("def area(side):", "a/area().", (-1, 4, 8), ""),
    ("def area(side):", "a/area().", (0, -8, 8), ""),
    ("def area(side):", "a/area().", (0, 90, 94), ""),
]


class TestWhetherADocumentDescribesTheFile:
    @staticmethod
    def _usable(root: Path, text: str, document: Any, backend: str = "scip_python") -> bool:
        return supplied_index._describes(document, text.encode(), backend) is not False

    @pytest.mark.parametrize(("right", "case"), [
        *((True, case) for case in READS_RIGHT), *((False, case) for case in READS_WRONG),
    ])
    def test_a_definition_against_its_text(self, root: Path, right: bool, case: Any) -> None:
        text, descriptors, span, local = case
        symbol = descriptors if descriptors.startswith("local ") else _symbol(descriptors)
        document = _document("x", (symbol, span))
        if local:
            document.symbols.add(symbol=symbol, display_name=local)
        assert self._usable(root, text, document) is right

    def test_a_local_the_index_says_nothing_of(self, root: Path) -> None:
        assert self._usable(root, "x = 1", _document("x", ("local 3", (0, 4, 5))))

    @pytest.mark.parametrize(("hover", "text", "right"), [
        ("```ts\nvar sum: number\n```", "sum", True),
        ("```ts\nvar sum: number\n```", "all", False),
        ("```ts\n(parameter) $v: number\n```", "$v", True),
        ("```ts\n(parameter) $v: number\n```", "xs", False),
        ("written by a person", "all", True),
    ])
    def test_a_typescript_local_is_named_by_its_hover_text(
        self, root: Path, hover: str, text: str, right: bool,
    ) -> None:
        document = _document("x", ("local 3", (0, 0, len(text))))
        document.symbols.add(symbol="local 3", documentation=[hover])
        assert self._usable(root, text, document, "scip_typescript") is right

    def test_one_right_reading_is_enough_for_a_position(self, root: Path) -> None:
        """A getter the compiler makes is defined at the property it is for."""
        getter: Definition = (_symbol("a/Box#getN()."), (0, 4, 5))
        assert self._usable(root, "val n = 1", _document("x", getter, (_symbol("a/Box#n."), (0, 4, 5))))
        assert not self._usable(root, "val n = 1", _document("x", getter))

    def test_one_wrong_position_is_enough_for_a_document(self, root: Path) -> None:
        wrong: Definition = (_symbol("shapes/side."), (1, 4, 8))
        assert self._usable(root, SOURCE, _document("x", AREA))
        assert not self._usable(root, SOURCE, _document("x", AREA, wrong))

    def test_a_reference_is_not_a_definition(self, root: Path) -> None:
        document = _document("x", AREA)
        document.occurrences.add(symbol=_symbol("a/other()."), range=(1, 4, 10))
        assert self._usable(root, SOURCE, document)

    @pytest.mark.parametrize(("encoding", "backend", "start"), [
        (1, "scip_python", 7), (2, "scip_python", 5), (3, "scip_python", 4),
        (0, "scip_python", 5), (0, "scip_java", 5), (0, "scip_typescript", 5),
        (0, "scip_go", 7), (0, "rust_analyzer", 7), (9, "scip_go", 7),
    ])
    def test_positions_count_what_the_index_says(
        self, root: Path, encoding: int, backend: str, start: int,
    ) -> None:
        """``"😀" area``: the character is 4 bytes, 2 UTF-16 units, 1 code point."""
        line = '"\U0001f600" area'
        for column in range(4, 9):
            document = _document("x", (_symbol("a/area()."), (0, column, column + 4)), encoding=encoding)
            assert self._usable(root, line, document, backend) is (column == start), column

    @pytest.mark.parametrize("start", [0, 1])
    def test_a_byte_order_mark_is_counted_or_not(self, root: Path, start: int) -> None:
        document = _document("x", (_symbol("a/area()."), (0, start, start + 4)))
        assert self._usable(root, "\ufeffarea = 1", document)
        assert not self._usable(root, "\ufeffsize = 1", document)


class TestSeveralIndexes:
    def test_they_are_joined_and_each_is_named_on_the_run(self, root: Path, given: Any) -> None:
        data = _index(_document("shapes.py"))
        paths, logged, run = _take(root, f"src={given(data)}", f"lib={given(data, 'b.scip')}")
        assert (paths, logged) == (["src/shapes.py", "lib/shapes.py"], [])
        first, second = run.toolchain["supplied_index"].split("; ")
        assert first.startswith("scip-python 9.9, paths from src, sha256 ")
        assert second.startswith("scip-python 9.9, paths from lib, sha256 ")

    def test_the_run_says_how_many_files_could_not_be_checked(self, root: Path, given: Any) -> None:
        """A document that places no name to compare is used as it is, and
        the record says so; one that is left out is not counted here."""
        nameless = _document("src/shapes.py", (_symbol("shapes/"), (0, 0, 3)))
        stale = _document("lib/shapes.py", (AREA[0], (1, 4, 8)))
        paths, _, run = _take(root, given(_index(nameless, stale)))
        assert paths == ["src/shapes.py"]
        assert run.toolchain["supplied_index"].endswith(
            ", 1 of 1 files used unchecked (the index places no name in them)")

    def test_the_same_one_twice_is_one(self, root: Path, given: Any) -> None:
        data = _index(_document("src/shapes.py"))
        once = _take(root, given(data))
        again = _take(root, given(data), given(data, "copy.scip"), f".={given(data)}")
        assert again[0] == once[0] and len(supplied_indexes(root)) == 1
        assert again[2].toolchain == once[2].toolchain

    def test_a_file_two_describe_is_the_first_one_s(self, root: Path, given: Any) -> None:
        both = _index(_document("src/shapes.py"), _document("lib/shapes.py"))
        one = _index(_document("src/shapes.py"))
        assert _take(root, given(one), given(both, "b.scip"))[0] == ["src/shapes.py", "lib/shapes.py"]

    def test_a_file_one_of_them_describes_as_it_is_was_not_left_out(self, root: Path, given: Any) -> None:
        old = _index(_document("src/shapes.py", (AREA[0], (1, 4, 8))), _document("lib/shapes.py"))
        new = _index(_document("src/shapes.py"))
        for options in ((given(old), given(new, "b.scip")), (given(new, "b.scip"), given(old))):
            paths, logged, _ = _take(root, *options)
            assert sorted(paths) == ["lib/shapes.py", "src/shapes.py"] and not logged

    def test_each_goes_to_the_backend_of_its_producer(self, root: Path, given: Any) -> None:
        go = given(_index(_document("src/shapes.py"), tool="scip-go"), "go.scip")
        python = given(_index(_document("lib/shapes.py")))
        assert settle_supplied_indexes([go, python], root) == {"scip_go", "scip_python"}
        assert _take(root, go, python)[0] == ["lib/shapes.py"]
        assert _take(root, go, python, backend="scip_go")[0] == ["src/shapes.py"]
        run = AnalysisRun.create(pass_id="scip_java", version="1")
        assert take_supplied_index("scip_java", root, run=run, log=pytest.fail) is None
        assert "supplied_index" not in run.toolchain


class TestWhatTravels:
    def test_the_build_machine_s_path_is_nowhere(self, root: Path, given: Any) -> None:
        settle_supplied_indexes([given(_index(_document("src/shapes.py"), _document("gone.py")))], root)
        run = AnalysisRun.create(pass_id="scip_python", version="1")
        logged: List[str] = []
        data = take_supplied_index("scip_python", root, run=run, log=logged.append)
        assert data and b"secret" not in data
        assert "secret" not in json.dumps([run.to_dict(), logged, os.environ[SUPPLIED_INDEX_ENV_VAR]])

    def test_a_record_answers_for_its_own_repository_alone(self, root: Path, given: Any) -> None:
        settle_supplied_indexes([given(_index(_document("src/shapes.py")))], root)
        assert supplied_backends(root) == {"scip_python"}
        assert supplied_backends(root / "src" / "..") == {"scip_python"}
        assert not supplied_backends(root / "src") and not supplied_backends(None)
        assert not supplied_backends(root, {})

    def test_a_run_without_the_flag_has_none(self, root: Path, given: Any) -> None:
        settle_supplied_indexes([given(_index(_document("src/shapes.py")))], root)
        assert settle_supplied_indexes([], root) == frozenset()
        assert not supplied_indexes(root)

    def test_an_index_rewritten_during_the_run_is_not_used(self, root: Path, given: Any) -> None:
        settle_supplied_indexes([given(_index(_document("src/shapes.py")))], root)
        given(_index(_document("lib/shapes.py")))
        run = AnalysisRun.create(pass_id="scip_python", version="1")
        with pytest.raises(SuppliedIndexError, match="changed while hypergumbo was running"):
            take_supplied_index("scip_python", root, run=run, log=pytest.fail)

    def test_a_project_s_config_cannot_choose_an_index(self, root: Path) -> None:
        for text in ('scip_index = "x.scip"\n', '[backends]\nscip_index = "x.scip"\n'):
            (root / ".hypergumbo.toml").write_text(text)
            with pytest.raises(ConfigError, match="scip_index"):
                load_layered_config(repo_root=root)


class TestTheRestOfTheRun:
    def test_the_cache_key_is_the_content_and_the_directory(self, root: Path, given: Any) -> None:
        data = _index(_document("shapes.py"))
        settle_supplied_indexes([], root)
        assert cache_token(root) == ""
        keys = [_get_results_cache_dir(root, create=False)]
        for options in (
            [f"src={given(data)}"], [f"lib={given(data)}"],
            [f"src={given(_index(_document('shapes.py'), _document('b.py')), 'b.scip')}"],
            [f"src={given(data)}", f"lib={given(data)}"],
        ):
            settle_supplied_indexes(options, root)
            keys.append(_get_results_cache_dir(root, create=False))
        assert len(set(keys)) == len(keys)
        settle_supplied_indexes([f"src={given(data, 'elsewhere.scip')}"], root)
        assert _get_results_cache_dir(root, create=False) == keys[1]

    def test_every_supplied_backend_counts_as_running_and_none_is_probed(
        self, root: Path, given: Any,
    ) -> None:
        def probed() -> bool:
            raise AssertionError("a program was looked for")

        settle_supplied_indexes(
            [given(_index(_document("src/shapes.py"), tool=tool), tool) for tool in PRODUCERS], root)
        assert resolved_backend_set(
            repo_root=root, is_available=probed, is_scip_python_available=probed,
            is_scip_typescript_available=probed, is_scip_go_available=probed,
            is_scip_java_available=probed,
        ) == ("rust_analyzer", "scip_python", "scip_typescript", "scip_go", "scip_java")

    def test_nobody_is_asked_about_a_backend_that_does_not_run(self, root: Path, given: Any) -> None:
        (root / "Cargo.toml").write_text('[package]\nname = "x"\n')
        file = given(_index(_document("src/shapes.py"), tool="rust-analyzer"))

        def ask() -> None:
            settle_code_running_backends(
                root, interactive=False, installed=lambda backend, _root: backend == "rust_analyzer")

        with pytest.raises(BackendConsentNeeded):
            ask()
        settle_supplied_indexes([file], root)
        ask()

    def test_rust_analyzer_is_neither_disclosed_nor_suggested(
        self, root: Path, given: Any, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        asked: List[Optional[Path]] = []

        def probe(repo_root: Optional[Path] = None) -> bool:
            asked.append(repo_root)
            return True

        for module in (partial_install_warnings, taint_coverage):
            monkeypatch.setattr(module, "is_rust_analyzer_available", probe)
        monkeypatch.setenv("HYPERGUMBO_RUST_ANALYZER", "1")
        profile = RepoProfile(languages={"rust": LanguageStats(files=1, loc=1)})

        def said() -> Tuple[int, Any]:
            found = partial_install_warnings.check_partial_install_warnings(
                profile, LinkerContext(repo_root=root), emit_warnings=False, repo_root=root)
            return (sum("build.rs" in warning.message for warning in found),
                    taint_coverage._higher_fidelity_backends_available({"rust"}, root))

        assert said() == (1, {"rust": "rust-analyzer"}) and asked == [root, root]
        settle_supplied_indexes([given(_index(_document("src/shapes.py"), tool="rust-analyzer"))], root)
        assert said() == (0, {}) and asked == [root, root]


class TestTheFlag:
    """Through ``main``: the two spellings, the exit codes, and what is said."""

    @staticmethod
    def _main(capsys: pytest.CaptureFixture[str], *argv: str) -> Tuple[int, str]:
        try:
            code = main(list(argv))
        except SystemExit as exc:
            code = int(str(exc.code))
        return code, capsys.readouterr().err

    @pytest.mark.parametrize("argv", [
        ("--scip-index", "{file}", "symbols", "{root}"),
        ("symbols", "{root}", "--scip-index", "{file}"),
        ("symbols", "--scip-index={file}", "{root}"),
        ("--scip-ind", "{file}", "symbols", "{root}"),
    ])
    def test_it_is_accepted_wherever_backend_is(
        self, root: Path, given: Any, capsys: pytest.CaptureFixture[str], argv: Tuple[str, ...],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        file = given(_index(_document("src/shapes.py")))
        seen: List[Any] = []
        monkeypatch.setattr("hypergumbo_core.cli._apply_backend_choice", lambda *args: seen.append(args))
        words = [word.format(file=file, root=root) for word in argv]
        # The backend its index names is not looked for, even when named as well.
        assert self._main(capsys, *words, "--backend", "scip-python", "--backend", "scip-go")[0] in (0, 1)
        assert [choice for choice, _root in seen] == ["scip-go"]
        assert supplied_backends(root) == {"scip_python"}
        main(["symbols", str(root)])
        assert not supplied_backends(root)

    @pytest.mark.parametrize("argv", [
        ("survey", ".", "--scip-index"), ("survey", ".", "--scip-index="),
        ("survey", ".", "--scip-index", "--debug"),
    ])
    def test_a_value_is_needed(self, capsys: pytest.CaptureFixture[str], argv: Tuple[str, ...]) -> None:
        code, said = self._main(capsys, *argv)
        assert code == 2 and "argument --scip-index: expected one argument" in said

    def test_after_two_dashes_it_is_a_word_like_any_other(self, capsys: pytest.CaptureFixture[str]) -> None:
        code, said = self._main(capsys, "survey", "--", "--scip-index")
        assert code != 0 and "expected one argument" not in said

    def test_tree_sitter_and_an_index_contradict_each_other(
        self, root: Path, given: Any, capsys: pytest.CaptureFixture[str],
    ) -> None:
        file = given(_index(_document("src/shapes.py")))
        code, said = self._main(
            capsys, "survey", str(root), "--backend", "tree-sitter", "--scip-index", file)
        assert code == 2 and "--backend tree-sitter means no type-checker backend" in said

    def test_a_mistake_is_one_line_before_anything_is_analysed(
        self, root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        out = tmp_path / "map.json"
        code, said = self._main(
            capsys, "survey", str(root), "--out", str(out), "--scip-index", str(tmp_path / "no.scip"))
        assert code == 2 and not out.exists()
        assert said == (
            f"hypergumbo: error: cannot read the SCIP index {tmp_path / 'no.scip'}: "
            "No such file or directory\n")

    def test_a_command_that_analyses_nothing_says_the_index_is_not_used(
        self, root: Path, given: Any, capsys: pytest.CaptureFixture[str],
    ) -> None:
        file = given(_index(_document("src/shapes.py")))
        said = self._main(capsys, "catalog", "--scip-index", file)[1]
        assert "--scip-index is not used" in said and SUPPLIED_INDEX_ENV_VAR not in os.environ
        assert "--scip-index is not used" not in self._main(capsys, "catalog")[1]
