# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--scip-index`` with scip-python's index: the survey is the one the backend makes itself.
"""
# covers: packages/hypergumbo-lang-scip-python/src/hypergumbo_lang_scip_python/analyzer.py
# covers: packages/hypergumbo-lang-scip-python/src/hypergumbo_lang_scip_python/gate.py
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import hypergumbo_core.scip_python_install as install
import hypergumbo_lang_scip_python.analyzer as analyzer
from helpers_supplied_index import copy_of, graph, left_out, refuse_launches, supplied_run, survey
from recorded_scip_python_0_6_6 import sample_project_index_bytes, sample_project_root


def _launched(root: Path, data: bytes, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The survey in which the backend runs: its program gives the recorded bytes."""
    with monkeypatch.context() as patch:
        patch.setenv("HYPERGUMBO_SCIP_PYTHON", "1")
        patch.setattr(install, "is_scip_python_available", lambda **_: True)
        patch.setattr(analyzer, "run_scip_python_index", lambda *_args, **_options: data)
        return survey(root)


def test_a_supplied_index_gives_the_graph_of_the_backend_s_own_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = copy_of(sample_project_root(), tmp_path / "project")
    data = sample_project_index_bytes()
    launched = _launched(root, data, monkeypatch)
    # Without the flag the graph is another one: the comparison can fail.
    assert graph(survey(root)) != graph(launched)
    index = tmp_path / "index.scip"
    index.write_bytes(data)
    refuse_launches(monkeypatch, "scip_python")
    supplied = survey(root, "--scip-index", str(index))
    assert graph(supplied) == graph(launched)
    run = supplied_run(supplied, "scip_python")
    assert run["nodes_emitted"] and not left_out(run)
    assert run["toolchain"]["supplied_index"].startswith("scip-python ")
    # Nor does a second copy of the index change it.
    copy = tmp_path / "copy.scip"
    copy.write_bytes(data)
    twice = survey(root, "--scip-index", str(index), "--scip-index", str(copy), "--scip-index", str(index))
    assert graph(twice) == graph(supplied)


def test_a_file_edited_since_is_left_to_the_syntax_arm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = copy_of(sample_project_root(), tmp_path / "project")
    index = tmp_path / "index.scip"
    index.write_bytes(sample_project_index_bytes())
    refuse_launches(monkeypatch, "scip_python")
    whole = survey(root, "--scip-index", str(index))
    edited, *others = sorted({
        node["path"] for node in whole["nodes"] if "scip" in node["origin"] and node["path"]})
    assert others
    source = root / edited
    source.write_text("import os\n" + source.read_text())
    plain = survey(root)
    found = survey(root, "--scip-index", str(index))

    def of(behavior_map: dict[str, Any], path: str) -> list[str]:
        return [line for line in graph(behavior_map)[0] if f'"path": "{path}"' in line]

    def producers(behavior_map: dict[str, Any], path: str) -> set[str]:
        return {origin for node in behavior_map["nodes"] if node["path"] == path for origin in node["origin"]}

    (warning,) = left_out(supplied_run(found, "scip_python"))
    assert edited in warning and "changed since the index was made" in warning
    assert of(found, edited) == of(plain, edited) and "scip" not in producers(found, edited)
    assert all("scip" in producers(found, path) for path in others)
