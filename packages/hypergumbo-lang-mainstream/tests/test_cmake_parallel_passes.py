# SPDX-License-Identifier: AGPL-3.0-or-later
"""The CMake analyzer shares both passes among forked workers and gives the
serial output. A file's work on the target registry comes back as its steps
and is replayed in file order, so a ``target_link_libraries`` still sees
the targets of the files read before it (and of its own file above it), and
not those of a file read after it; a worker's file comes back without its
tree, and pass 2 parses the file again where it reads the commands."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.ir import NodeId
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.cmake import (
    CMakeAnalyzer,
    _CMakeFile,
    _cmake_link_edges,
    _cmake_root,
    _TargetDefined,
    _TargetLinked,
)

FILES = {
    "CMakeLists.txt": "project(Demo)\ninclude(cmake/helpers.cmake)\nadd_subdirectory(app)\n"
                      "add_subdirectory(lib)\nadd_library(core core.c)\n"
                      "target_link_libraries(core PUBLIC fmt::fmt)\nhelper(core)\n",
    "cmake/helpers.cmake": "function(helper t)\n  message(${t})\nendfunction()\n"
                           "macro(other_macro)\nendmacro()\n",
    # Read before lib/: ``lib`` is not yet a target when app links it.
    "app/CMakeLists.txt": "add_executable(app main.c)\n"
                          "target_link_libraries(app PRIVATE lib core)\nhelper(app)\n",
    "lib/CMakeLists.txt": "target_link_libraries(lib PRIVATE core)\nadd_library(lib lib.c)\n"
                          "target_link_libraries(lib PRIVATE core)\nother_macro()\n",
}


def test_forked_passes_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = CMakeAnalyzer().analyze(tmp_path)
    serial = output_of(result)
    links = [e for e in result.edges if e.edge_type == "links"]
    assert {e.is_resolved for e in links} == {True, False}
    assert {"includes", "calls"} <= {e.edge_type for e in result.edges}
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = CMakeAnalyzer().analyze(tmp_path)
        assert output_of(forked) == serial
        assert (forked.run.files_analyzed, forked.run.files_skipped) == (4, 0)
    assert forked_workers.stats["workers"] >= 8 and forked_workers.stats["failed"] == 0


def test_a_link_reads_the_registry_as_it_stands_at_its_step() -> None:
    registry: dict[str, str] = {"core": "cmake:core"}
    edges = _cmake_link_edges([
        _TargetLinked(target="lib", dependencies=["PRIVATE", "core"], line=1),  # no ``lib`` yet
        _TargetDefined(name="lib", symbol_id=NodeId("cmake:lib")),
        _TargetLinked(target="LIB", dependencies=["core", "zlib"], line=3),
    ], registry, "run")
    assert [(e.src, e.dst.startswith("cmake:core"), e.is_resolved) for e in edges] == [
        ("cmake:lib", True, True), ("cmake:lib", False, False),
    ]
    assert registry["lib"] == "cmake:lib"


def test_a_file_from_a_worker_is_sent_without_its_tree_and_parsed_again() -> None:
    parser = CMakeAnalyzer()._create_parser()
    source = b"helper(x)\n"
    info = _CMakeFile("CMakeLists.txt", source, parser.parse(source).root_node, [])
    state = info.__getstate__()
    assert state["root"] is None
    sent = _CMakeFile.__new__(_CMakeFile)
    sent.__dict__.update(state)
    assert _cmake_root(sent, parser).type == info.root.type
    assert sent.root is not None
