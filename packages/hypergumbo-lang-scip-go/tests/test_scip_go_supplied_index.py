# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--scip-index`` with scip-go's indexes: the survey is the one the backend makes itself.

The recording holds two modules with an index each, so it also shows two
indexes of one producer joined, and an index made in a sub-directory.
"""
# covers: packages/hypergumbo-lang-scip-go/src/hypergumbo_lang_scip_go/analyzer.py
# covers: packages/hypergumbo-lang-scip-go/src/hypergumbo_lang_scip_go/gate.py
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import hypergumbo_core.scip_go_install as install
import hypergumbo_lang_scip_go.invoke as invoke
from helpers_supplied_index import copy_of, graph, left_out, refuse_launches, supplied_run, survey
from hypergumbo_core.scip._generated import scip_pb2
from recorded_scip_go_0_2_10 import (
    sample_module_index_bytes,
    sample_module_root,
    sample_tools_index_bytes,
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return copy_of(sample_module_root(), tmp_path / "project")


def _launched(root: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The survey in which the backend runs: its program gives the recorded bytes."""
    def program(_repo: Path, module: Path, **_options: Any) -> bytes:
        return sample_tools_index_bytes() if module.name == "tools" else sample_module_index_bytes()

    with monkeypatch.context() as patch:
        patch.setenv("HYPERGUMBO_SCIP_GO", "1")
        patch.setattr(install, "is_scip_go_available", lambda **_: True)
        patch.setattr(invoke, "run_scip_go_index", program)
        return survey(root)


def _index(tmp_path: Path, name: str, data: bytes) -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def test_two_supplied_indexes_give_the_graph_of_the_backend_s_own_run(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched = _launched(root, monkeypatch)
    main_index = _index(tmp_path, "main.scip", sample_module_index_bytes())
    tools_index = _index(tmp_path, "tools.scip", sample_tools_index_bytes())
    refuse_launches(monkeypatch, "scip_go")
    supplied = survey(root, "--scip-index", main_index, "--scip-index", f"tools={tools_index}")
    assert graph(supplied) == graph(launched)
    run = supplied_run(supplied, "scip_go")
    assert run["nodes_emitted"] and not left_out(run)
    assert "paths from tools" in run["toolchain"]["supplied_index"]
    assert "supplied_index" not in supplied_run(launched, "scip_go")["toolchain"]
    # Without the flag the graph is another one: the comparison can fail.
    assert graph(survey(root)) != graph(launched)


def test_an_index_kept_where_it_was_made_needs_no_directory(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    refuse_launches(monkeypatch, "scip_go")
    beside = _index(root, "tools/index.scip", sample_tools_index_bytes())
    elsewhere = _index(tmp_path, "tools.scip", sample_tools_index_bytes())
    found = survey(root, "--scip-index", beside)
    assert supplied_run(found, "scip_go")["nodes_emitted"]
    assert graph(found) == graph(survey(root, "--scip-index", f"tools={elsewhere}"))


def test_a_module_version_the_indexer_was_given_elsewhere_does_not_split_the_modules(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In CI scip-go writes the repository's tag as the module's version."""
    def tagged(data: bytes) -> bytes:
        index: Any = scip_pb2.Index()  # type: ignore[attr-defined]
        index.ParseFromString(data)
        for document in index.documents:
            for record in (*document.occurrences, *document.symbols):
                record.symbol = record.symbol.replace("example.com/sample 0 ", "example.com/sample v1.4.2 ")
        return bytes(index.SerializeToString())

    refuse_launches(monkeypatch, "scip_go")
    assert tagged(sample_tools_index_bytes()) != sample_tools_index_bytes()
    graphs = [
        graph(survey(
            root, "--scip-index", _index(tmp_path, "main.scip", change(sample_module_index_bytes())),
            "--scip-index", "tools=" + _index(tmp_path, "tools.scip", sample_tools_index_bytes())))
        for change in (bytes, tagged)
    ]
    assert graphs[0] == graphs[1]


def test_a_repository_without_go_mod_can_still_be_given_an_index(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for module_file in root.rglob("go.mod"):
        module_file.unlink()
    refuse_launches(monkeypatch, "scip_go")
    found = survey(root, "--scip-index", _index(tmp_path, "main.scip", sample_module_index_bytes()))
    assert supplied_run(found, "scip_go")["nodes_emitted"]
