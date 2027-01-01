# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--scip-index`` with scip-typescript's index: the survey is the one the backend makes itself.
"""
# covers: packages/hypergumbo-lang-scip-typescript/src/hypergumbo_lang_scip_typescript/analyzer.py
# covers: packages/hypergumbo-lang-scip-typescript/src/hypergumbo_lang_scip_typescript/gate.py
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import pytest

import hypergumbo_core.scip_typescript_install as install
import hypergumbo_lang_scip_typescript.analyzer as analyzer
from helpers_supplied_index import copy_of, graph, left_out, refuse_launches, supplied_run, survey
from recorded_scip_typescript_0_4_0 import (
    corpus_project_index_bytes,
    corpus_project_root,
    heritage_project_index_bytes,
    heritage_project_root,
    library_project_index_bytes,
    library_project_root,
    sample_project_index_bytes,
    sample_project_root,
    site_project_index_bytes,
    site_project_root,
)


def _launched(root: Path, data: bytes, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The survey in which the backend runs: its program gives the recorded bytes."""
    with monkeypatch.context() as patch:
        patch.setenv("HYPERGUMBO_SCIP_TYPESCRIPT", "1")
        patch.setattr(install, "is_scip_typescript_available", lambda **_: True)
        patch.setattr(analyzer, "index_projects", lambda *_args, **_options: data)
        return survey(root)


@pytest.mark.parametrize(("project", "index_bytes"), [
    (corpus_project_root, corpus_project_index_bytes),
    (heritage_project_root, heritage_project_index_bytes),
    (library_project_root, library_project_index_bytes),
    (sample_project_root, sample_project_index_bytes),
    (site_project_root, site_project_index_bytes),
])
def test_a_supplied_index_gives_the_graph_of_the_backend_s_own_run(
    project: Callable[[], Path], index_bytes: Callable[[], bytes],
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = copy_of(project(), tmp_path / "project")
    data = index_bytes()
    launched = _launched(root, data, monkeypatch)
    # Without the flag the graph is another one: the comparison can fail.
    assert graph(survey(root)) != graph(launched)
    index = tmp_path / "index.scip"
    index.write_bytes(data)
    refuse_launches(monkeypatch, "scip_typescript")
    supplied = survey(root, "--scip-index", str(index))
    assert graph(supplied) == graph(launched)
    run = supplied_run(supplied, "scip_typescript")
    assert run["nodes_emitted"] and not left_out(run)
    assert run["toolchain"]["supplied_index"].startswith("scip-typescript ")
